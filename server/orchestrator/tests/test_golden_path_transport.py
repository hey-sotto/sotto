# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Phase 0 golden path: transport connectivity through the orchestrator client.

This is the single automated `test:ci` slice that proves the Phase 0 transport
works end to end from the orchestrator's point of view (docs/specs/testing.md
section 8, docs/specs/transport.md section 9). It brings up two sidecar
instances (a listener and a dialer, each exposing its own local control socket),
has the dialer connect to the listener **by public key** (NodeId), and
round-trips a message through the real :class:`SidecarClient` and its
:class:`DataTunnel`. A third, unallowlisted peer is rejected at accept time with
``peer_not_allowed`` and never reaches the backend.

The iroh QUIC hop is replaced by an in-process loopback stand-in, exactly as the
testing contract prescribes for the CI tier ("run against a fake/in-process iroh
transport, asserting on the accept/reject decision", testing.md section 7). The
real two-real-sidecar slice over iroh lives in the Rust crate
(`sidecar/tests/loopback.rs`, the Sidecar CI job); the real-NAT/cellular slice is
`test:manual`/`test:hardware` and tracked separately (issue #14). Everything here
runs on loopback with no external network: the fake listener never binds a public
interface and no relay is contacted.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest

from orchestrator.sidecar import (
    DataTunnel,
    SidecarClient,
    SidecarRPCError,
)

# Distinct 64-hex NodeIds (the ed25519 public keys the real sidecar would mint).
# The fake transport authenticates on these strings just as the listener's trust
# store authenticates on the real NodeId (transport spec section 5.2).
_LISTENER_ID = "d75a3f00000000000000000000000000000000000000000000000000000000e0"
_DIALER_ID = "a91c000000000000000000000000000000000000000000000000000000000007"
_INTRUDER_ID = "beefbeef" + "0" * 48 + "deadbeef"

# The trivial loopback service the listener bridges accepted tunnels to. It frames
# its reply by the end of the request headers, so the raw tunnel carries an
# ordinary HTTP/1.1 exchange without the sidecar imposing any framing of its own.
_HEALTH_REQUEST = b"GET /health HTTP/1.1\r\nHost: sotto\r\n\r\n"
_HEALTH_BODY = b'{"status":"ok","version":"0.1.0"}'
_HEALTH_RESPONSE = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: application/json\r\n"
    b"Content-Length: " + str(len(_HEALTH_BODY)).encode() + b"\r\n"
    b"\r\n" + _HEALTH_BODY
)


def _ok(rid: object, result: dict[str, object]) -> bytes:
    return (json.dumps({"id": rid, "ok": True, "result": result}) + "\n").encode()


def _err(rid: object, code: str, message: str) -> bytes:
    frame = {"id": rid, "ok": False, "error": {"code": code, "message": message}}
    return (json.dumps(frame) + "\n").encode()


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction of a byte bridge until the source reaches EOF."""
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            writer.write_eof()


async def _bridge(
    a_reader: asyncio.StreamReader,
    a_writer: asyncio.StreamWriter,
    b_reader: asyncio.StreamReader,
    b_writer: asyncio.StreamWriter,
) -> None:
    """Splice two stream pairs together bidirectionally until both halves close."""
    await asyncio.gather(_pipe(a_reader, b_writer), _pipe(b_reader, a_writer))
    for writer in (a_writer, b_writer):
        with contextlib.suppress(OSError):
            writer.close()


class _ControlServer:
    """A local NDJSON control socket shared by both fake sidecar roles.

    It answers ``hello``, ``node.info``, and ``status`` (the identity surface the
    orchestrator client uses to discover a peer's reachable address) and can push
    unsolicited events to every connected client. Subclasses handle the role's
    remaining methods, in particular the dialer's ``tunnel.open`` upgrade.

    Arguments:
        role: The role reported by ``hello`` (``listen`` or ``dial``).
        node_id: This sidecar's own NodeId, echoed by ``hello`` and ``node.info``.
    """

    def __init__(self, *, role: str, node_id: str) -> None:
        self.role = role
        self.node_id = node_id
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start_control(self, path: Path) -> None:
        """Bind the control socket at ``path`` (clearing any stale socket first)."""
        if path.exists():
            path.unlink()
        self._server = await asyncio.start_unix_server(self._handle_control, path=str(path))

    async def stop(self) -> None:
        """Drop live control clients and stop accepting new ones."""
        for writer in list(self._writers):
            with contextlib.suppress(OSError):
                writer.close()
        self._writers.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def broadcast_event(self, name: str, data: dict[str, object]) -> None:
        """Push an event line to every connected control client."""
        line = (json.dumps({"event": name, "data": data}) + "\n").encode()
        for writer in list(self._writers):
            with contextlib.suppress(OSError):
                writer.write(line)
                await writer.drain()

    async def _handle_control(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writers.add(writer)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                req = json.loads(raw)
                method = req.get("method")
                if method == "tunnel.open":
                    # The same connection flips to raw passthrough on success, so it
                    # never returns to control dispatch (transport spec 2.2).
                    await self._handle_tunnel(req, reader, writer)
                    return
                writer.write(self._dispatch(req))
                await writer.drain()
        except (ConnectionResetError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writers.discard(writer)
            with contextlib.suppress(OSError):
                writer.close()

    def _dispatch(self, req: dict[str, object]) -> bytes:
        rid = req.get("id")
        method = req.get("method")
        if method == "hello":
            return _ok(
                rid,
                {
                    "protocol_version": 1,
                    "role": self.role,
                    "node_id": self.node_id,
                    "sidecar_version": "0.1.0",
                    "tcp_port": 0,
                },
            )
        if method == "node.info":
            return _ok(rid, {"node_id": self.node_id, "node_addr": self._node_addr()})
        if method == "status":
            return _ok(rid, {"bound": True, "trusted_peers": 1, "active_tunnels": 0})
        return _err(rid, "unknown_method", f"unknown method: {method}")

    def _node_addr(self) -> dict[str, object]:
        return {"node_id": self.node_id, "relay_url": None, "direct_addresses": []}

    async def _handle_tunnel(
        self,
        req: dict[str, object],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        # Only a dialer accepts tunnel.open; a listener rejects it (spec 2.6).
        writer.write(_err(req.get("id"), "unknown_method", "tunnel.open is dialer-only"))
        await writer.drain()


class FakeListenerSidecar(_ControlServer):
    """A fake home-node sidecar: a control socket plus a loopback data endpoint.

    The data endpoint stands in for the listener's iroh ``Endpoint``. On every
    inbound "connection" it reads the dialer's NodeId and enforces the allowlist
    before any data flows (transport spec section 5.2): an allowed peer is bridged
    to the backend and announced with a ``tunnel.accepted`` event; an unknown peer
    is dropped with ``peer_not_allowed`` and no event is emitted.

    Arguments:
        node_id: This listener's NodeId.
        allowlist: The set of dialer NodeIds admitted (the trust store).
        backend: The loopback ``(host, port)`` an accepted tunnel bridges to.
    """

    def __init__(self, *, node_id: str, allowlist: set[str], backend: tuple[str, int]) -> None:
        super().__init__(role="listen", node_id=node_id)
        self.allowlist = allowlist
        self.backend = backend
        self.accepted: list[str] = []
        self.rejected: list[str] = []
        self._data_server: asyncio.Server | None = None
        self._data_port = 0

    async def start(self, control_path: Path) -> None:
        """Bind the data endpoint on loopback and the control socket."""
        self._data_server = await asyncio.start_server(self._handle_data, "127.0.0.1", 0)
        self._data_port = self._data_server.sockets[0].getsockname()[1]
        await self.start_control(control_path)

    async def stop(self) -> None:
        await super().stop()
        if self._data_server is not None:
            self._data_server.close()
            await self._data_server.wait_closed()
            self._data_server = None

    def _node_addr(self) -> dict[str, object]:
        # A loopback-only direct address; no relay is used (relay disabled).
        return {
            "node_id": self.node_id,
            "relay_url": None,
            "direct_addresses": [f"127.0.0.1:{self._data_port}"],
        }

    async def _handle_data(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        raw = await reader.readline()
        if not raw:
            writer.close()
            return
        dialer_id = json.loads(raw).get("dialer_node_id")
        if dialer_id not in self.allowlist:
            # Enforcement point: reject before bridging, emit no tunnel.accepted.
            self.rejected.append(dialer_id)
            writer.write((json.dumps({"ok": False, "code": "peer_not_allowed"}) + "\n").encode())
            await writer.drain()
            writer.close()
            return
        self.accepted.append(dialer_id)
        await self.broadcast_event("tunnel.accepted", {"node_id": dialer_id})
        writer.write((json.dumps({"ok": True}) + "\n").encode())
        await writer.drain()
        backend_reader, backend_writer = await asyncio.open_connection(*self.backend)
        await _bridge(reader, writer, backend_reader, backend_writer)


class FakeDialerSidecar(_ControlServer):
    """A fake client-node sidecar that dials a listener by NodeId.

    On ``tunnel.open`` it connects to the listener's loopback data endpoint
    (learned from the ``node_addr`` hint), presents its own NodeId, and on
    acceptance upgrades the control connection to raw byte passthrough, bridging
    the orchestrator client to the listener (transport spec 8.3). A rejection is
    surfaced with the machine code the listener returned, which the orchestrator
    client maps to :class:`SidecarRPCError`.

    Arguments:
        node_id: This dialer's NodeId, presented to the listener on dial.
    """

    def __init__(self, *, node_id: str) -> None:
        super().__init__(role="dial", node_id=node_id)

    async def start(self, control_path: Path) -> None:
        await self.start_control(control_path)

    async def _handle_tunnel(
        self,
        req: dict[str, object],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        params = req.get("params") or {}
        node_addr = params.get("node_addr") or {}
        addresses = node_addr.get("direct_addresses") or []
        rid = req.get("id")
        if not addresses:
            writer.write(_err(rid, "dial_failed", "no direct address for peer"))
            await writer.drain()
            return
        host, port = addresses[0].rsplit(":", 1)
        listener_reader, listener_writer = await asyncio.open_connection(host, int(port))
        # Dial by public key: present our NodeId for the listener to authenticate.
        listener_writer.write((json.dumps({"dialer_node_id": self.node_id}) + "\n").encode())
        await listener_writer.drain()
        verdict = json.loads(await listener_reader.readline())
        if not verdict.get("ok"):
            writer.write(_err(rid, verdict.get("code", "dial_failed"), "listener rejected dial"))
            await writer.drain()
            listener_writer.close()
            return
        writer.write(_ok(rid, {"direct": True, "relay_url": None}))
        await writer.drain()
        # This control connection is now a raw tunnel to the listener.
        await _bridge(reader, writer, listener_reader, listener_writer)


async def _serve_health_backend() -> tuple[asyncio.Server, tuple[str, int]]:
    """Start the loopback ``/health`` service the listener bridges tunnels to."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buffer = b""
        try:
            while b"\r\n\r\n" not in buffer:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buffer += chunk
            writer.write(_HEALTH_RESPONSE)
            await writer.drain()
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, ("127.0.0.1", port)


async def _read_exact(tunnel: DataTunnel, count: int, *, timeout: float = 5.0) -> bytes:
    """Read exactly ``count`` bytes from a data tunnel, or fail on timeout."""

    async def _drain() -> bytes:
        buffer = b""
        while len(buffer) < count:
            chunk = await tunnel.receive(count - len(buffer))
            if not chunk:
                break
            buffer += chunk
        return buffer

    return await asyncio.wait_for(_drain(), timeout)


class _Harness:
    """The two live sidecar instances plus the backend, wired for one test.

    Arguments:
        listener: The fake home-node sidecar.
        dialer: The fake client-node sidecar.
        listener_sock: The listener's control socket path.
        dialer_sock: The dialer's control socket path.
    """

    def __init__(
        self,
        listener: FakeListenerSidecar,
        dialer: FakeDialerSidecar,
        listener_sock: Path,
        dialer_sock: Path,
    ) -> None:
        self.listener = listener
        self.dialer = dialer
        self.listener_sock = listener_sock
        self.dialer_sock = dialer_sock


HarnessFactory = Callable[[set[str], str], Awaitable[_Harness]]


@pytest.fixture
async def build_harness() -> AsyncIterator[HarnessFactory]:
    """Yield a factory that stands up a listener/dialer pair and a backend.

    The factory takes the listener's allowlist and the dialer's NodeId, so a test
    can build either the paired (trusted) topology or the intruder (untrusted)
    one. All sockets and servers are torn down when the test ends.
    """
    directory = Path(tempfile.mkdtemp(dir="/tmp"))
    created: list[FakeListenerSidecar | FakeDialerSidecar] = []
    servers: list[asyncio.Server] = []

    async def factory(allowlist: set[str], dialer_id: str) -> _Harness:
        backend_server, backend_addr = await _serve_health_backend()
        servers.append(backend_server)
        listener = FakeListenerSidecar(
            node_id=_LISTENER_ID, allowlist=allowlist, backend=backend_addr
        )
        dialer = FakeDialerSidecar(node_id=dialer_id)
        listener_sock = directory / "listen.sock"
        dialer_sock = directory / "dial.sock"
        await listener.start(listener_sock)
        await dialer.start(dialer_sock)
        created.extend((listener, dialer))
        return _Harness(listener, dialer, listener_sock, dialer_sock)

    try:
        yield factory
    finally:
        for node in created:
            await node.stop()
        for server in servers:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        for child in directory.iterdir():
            with contextlib.suppress(OSError):
                child.unlink()
        directory.rmdir()


async def test_golden_path_round_trips_a_message_through_the_client(
    build_harness: HarnessFactory,
) -> None:
    # Two sidecar instances, the dialer trusted by the listener's allowlist.
    harness = await build_harness({_DIALER_ID}, _DIALER_ID)

    # The orchestrator learns the listener's reachable address by NodeId.
    async with SidecarClient(harness.listener_sock) as listener_client:
        info = await listener_client.node_info()
        assert info.node_id == _LISTENER_ID
        node_addr = {
            "node_id": info.node_id,
            "direct_addresses": info.node_addr.direct_addresses,
        }

        async with listener_client.subscribe() as events:
            # The dialer opens a tunnel to the listener by public key and the
            # orchestrator-side client round-trips a real request over it.
            async with (
                SidecarClient(harness.dialer_sock) as dialer_client,
                dialer_client.open_tunnel(_LISTENER_ID, node_addr) as tunnel,
            ):
                assert tunnel.direct is True
                await tunnel.send(_HEALTH_REQUEST)
                response = await _read_exact(tunnel, len(_HEALTH_RESPONSE))
                assert response == _HEALTH_RESPONSE
                assert _HEALTH_BODY in response

            # The listener admitted exactly the trusted dialer and announced it.
            assert harness.listener.accepted == [_DIALER_ID]
            assert harness.listener.rejected == []
            event = await asyncio.wait_for(events.__anext__(), timeout=5.0)
            assert event.name == "tunnel.accepted"
            assert event.data == {"node_id": _DIALER_ID}


async def test_unallowlisted_peer_is_rejected(build_harness: HarnessFactory) -> None:
    # The listener's allowlist trusts the paired dialer, not the intruder.
    harness = await build_harness({_DIALER_ID}, _INTRUDER_ID)

    async with SidecarClient(harness.listener_sock) as listener_client:
        info = await listener_client.node_info()
        node_addr = {
            "node_id": info.node_id,
            "direct_addresses": info.node_addr.direct_addresses,
        }

        async with listener_client.subscribe() as events:
            async with SidecarClient(harness.dialer_sock) as dialer_client:
                with pytest.raises(SidecarRPCError) as excinfo:
                    async with dialer_client.open_tunnel(_LISTENER_ID, node_addr):
                        pass
            assert excinfo.value.code == "peer_not_allowed"

            # The intruder was rejected at accept time; nothing was bridged and no
            # acceptance was announced.
            assert harness.listener.rejected == [_INTRUDER_ID]
            assert harness.listener.accepted == []
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(events.__anext__(), timeout=0.3)
