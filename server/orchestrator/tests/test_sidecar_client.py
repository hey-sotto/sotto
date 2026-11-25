# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the orchestrator-side sidecar client.

Everything runs against a fake sidecar (:class:`FakeSidecar`) that speaks the
NDJSON control protocol from docs/specs/transport.md over a real temp Unix
domain socket. No external network is touched. The fake mirrors the wire shapes
the Rust sidecar actually emits (transport spec sections 2.3 to 2.7).
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from orchestrator import sync
from orchestrator.sidecar import (
    NodeInfo,
    SidecarAlpnMismatchError,
    SidecarClient,
    SidecarError,
    SidecarEvent,
    SidecarProtocolError,
    SidecarRPCError,
    SidecarTimeoutError,
    SidecarUnavailableError,
    Status,
    TrustPeer,
)

_PEER = "a91c000000000000000000000000000000000000000000000000000000000007"
_NODE = "d75a3f00000000000000000000000000000000000000000000000000000000e0"


class FakeSidecar:
    """An asyncio Unix-socket server that speaks the sidecar control protocol.

    Arguments:
        role: The sidecar role reported by ``hello`` (``listen`` or ``dial``).
        node_id: This fake's own NodeId, echoed by ``hello`` and ``node.info``.
        peers: Initial trust-store peers used by ``trust.list`` / ``trust.revoke``.
    """

    def __init__(
        self,
        *,
        role: str = "listen",
        node_id: str = _NODE,
        peers: list[dict[str, object]] | None = None,
    ) -> None:
        self.role = role
        self.node_id = node_id
        self.peers = peers if peers is not None else []
        self.protocol_version = 1
        # Methods for which the fake never sends a response (drives request timeout).
        self.stall_methods: set[str] = set()
        # Methods for which the fake drops the connection without responding.
        self.drop_methods: set[str] = set()
        # Methods the fake executes (recording them) and then drops the connection
        # without responding, modelling a request whose response is lost to a crash.
        self.execute_then_drop: set[str] = set()
        # Every method the fake actually received and executed, in order.
        self.received: list[str] = []
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self.hello_params: list[dict[str, object]] = []
        # The params of every control.attach the fake received, in order.
        self.attach_params: list[dict[str, object]] = []
        # When set, control.attach waits for it before answering, the way the real
        # sidecar waits for a phone stream, and counts a client that hangs up
        # (closes or half-closes its write side) while it waits.
        self.attach_hold: asyncio.Event | None = None
        self.attach_hangups = 0
        # When True, control.attach behaves like a sidecar that predates the sync
        # ALPN: it ignores the params and answers with no ``alpn`` at all.
        self.attach_legacy = False
        # When set, control.attach echoes this ALPN instead of the requested one.
        self.attach_alpn_override: str | None = None
        # How many attached passthroughs the client has closed (read EOF).
        self.passthrough_closed = 0

    async def start(self, path: Path) -> None:
        """Bind the server to ``path`` (removing any stale socket first)."""
        if path.exists():
            path.unlink()
        self._server = await asyncio.start_unix_server(self._handle, path=str(path))

    async def stop(self) -> None:
        """Drop every live connection and stop accepting new ones."""
        for writer in list(self._writers):
            writer.close()
        self._writers.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def emit_event(self, name: str, data: dict[str, object]) -> None:
        """Push an unsolicited event line to every connected control client."""
        line = (json.dumps({"event": name, "data": data}) + "\n").encode()
        for writer in list(self._writers):
            writer.write(line)
            await writer.drain()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                req = json.loads(raw)
                method = req.get("method")
                if method in self.drop_methods:
                    break
                if method in self.execute_then_drop:
                    self._dispatch(req)
                    break
                if method in self.stall_methods:
                    continue
                if method == "tunnel.open":
                    await self._tunnel(req, reader, writer)
                    return
                if method == "control.attach":
                    await self._control_attach(req, reader, writer)
                    return
                response = self._dispatch(req)
                writer.write((json.dumps(response) + "\n").encode())
                await writer.drain()
        except (ConnectionResetError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    def _dispatch(self, req: dict[str, object]) -> dict[str, object]:
        rid = req.get("id")
        method = req.get("method")
        if isinstance(method, str):
            self.received.append(method)
        if method == "hello":
            self.hello_params.append(req.get("params") or {})
            return _ok(
                rid,
                {
                    "protocol_version": self.protocol_version,
                    "role": self.role,
                    "node_id": self.node_id,
                    "sidecar_version": "0.1.0",
                    "tcp_port": 0,
                },
            )
        if method == "node.info":
            return _ok(
                rid,
                {
                    "node_id": self.node_id,
                    "node_addr": {
                        "node_id": self.node_id,
                        "relay_url": "https://relay.sotto.example",
                        "direct_addresses": ["192.168.1.42:51820"],
                    },
                },
            )
        if method == "status":
            live = sum(1 for p in self.peers if not p.get("revoked"))
            return _ok(rid, {"bound": True, "trusted_peers": live, "active_tunnels": 0})
        if method == "trust.list":
            return _ok(rid, {"peers": self.peers})
        if method == "trust.revoke":
            params = req.get("params") or {}
            target = params.get("node_id")
            for peer in self.peers:
                if peer.get("node_id") == target:
                    peer["revoked"] = True
                    return _ok(rid, {"revoked_node_id": target, "torn_down": 0})
            return _err(rid, "not_paired", "no such peer")
        return _err(rid, "unknown_method", f"unknown method: {method}")

    async def _tunnel(
        self,
        req: dict[str, object],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        rid = req.get("id")
        if self.role != "dial":
            writer.write((json.dumps(_err(rid, "unknown_method", "dialer-only")) + "\n").encode())
            await writer.drain()
            return
        writer.write((json.dumps(_ok(rid, {"direct": False, "relay_url": None})) + "\n").encode())
        await writer.drain()
        # Raw passthrough for the rest of the connection: echo everything back.
        while True:
            chunk = await reader.read(4096)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()

    async def _control_attach(
        self,
        req: dict[str, object],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        rid = req.get("id")
        if self.role != "listen":
            writer.write((json.dumps(_err(rid, "unknown_method", "listener-only")) + "\n").encode())
            await writer.drain()
            return
        # Deliver the verified peer NodeId out of band, once, then flip to raw
        # passthrough of the length-prefixed appctrl frames (echo them back).
        params = req.get("params") or {}
        assert isinstance(params, dict)
        self.attach_params.append(params)
        if self.attach_hold is not None:
            held = asyncio.ensure_future(self.attach_hold.wait())
            # Nothing is sent on an attach before its reply, so a read returns only
            # when the client hangs up.
            hangup = asyncio.ensure_future(reader.read(1))
            await asyncio.wait({held, hangup}, return_when=asyncio.FIRST_COMPLETED)
            if hangup.done():
                held.cancel()
                self.attach_hangups += 1
                return
            hangup.cancel()
            await asyncio.gather(hangup, return_exceptions=True)
        result: dict[str, object] = {"node_id": _PEER, "direct": True}
        if not self.attach_legacy:
            alpn = self.attach_alpn_override or params.get("alpn") or "sotto/ctrl/1"
            result["alpn"] = alpn
        writer.write((json.dumps(_ok(rid, result)) + "\n").encode())
        await writer.drain()
        while True:
            try:
                chunk = await reader.read(4096)
            except ConnectionError:
                chunk = b""
            if not chunk:
                self.passthrough_closed += 1
                break
            writer.write(chunk)
            await writer.drain()


def _ok(rid: object, result: dict[str, object]) -> dict[str, object]:
    return {"id": rid, "ok": True, "result": result}


def _err(rid: object, code: str, message: str) -> dict[str, object]:
    return {"id": rid, "ok": False, "error": {"code": code, "message": message}}


@pytest.fixture
def socket_path() -> AsyncIterator[Path]:
    """A short-lived temp socket path (kept short for the OS UDS length limit)."""
    directory = Path(tempfile.mkdtemp(dir="/tmp"))
    yield directory / "s.sock"
    for child in directory.iterdir():
        child.unlink()
    directory.rmdir()


async def _serve(fake: FakeSidecar, path: Path) -> FakeSidecar:
    await fake.start(path)
    return fake


async def test_connect_completes_hello_handshake(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            hello = await client.connect()
            assert hello.protocol_version == 1
            assert hello.role == "listen"
            assert hello.node_id == _NODE
            assert client.hello is hello
            # The client advertises the protocol range it supports.
            assert fake.hello_params[0]["protocol_min"] == 1
            assert fake.hello_params[0]["protocol_max"] == 1
    finally:
        await fake.stop()


async def test_node_info_round_trip(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            info = await client.node_info()
            assert isinstance(info, NodeInfo)
            assert info.node_id == _NODE
            assert info.node_addr.relay_url == "https://relay.sotto.example"
            assert info.node_addr.direct_addresses == ["192.168.1.42:51820"]
    finally:
        await fake.stop()


async def test_status_round_trip(socket_path: Path) -> None:
    peers = [{"node_id": _PEER, "label": "phone", "role": "dialer", "revoked": False}]
    fake = await _serve(FakeSidecar(peers=peers), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            status = await client.status()
            assert isinstance(status, Status)
            assert status.bound is True
            assert status.trusted_peers == 1
            assert status.active_tunnels == 0
    finally:
        await fake.stop()


async def test_trust_list_returns_typed_peers(socket_path: Path) -> None:
    peers = [
        {
            "node_id": _PEER,
            "label": "Pixel 8 (work)",
            "role": "dialer",
            "added_at": 1782931200,
            "added_via": "pair-sas-v1",
            "revoked": False,
            "revoked_at": None,
        }
    ]
    fake = await _serve(FakeSidecar(peers=peers), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            listed = await client.trust_list()
            assert len(listed) == 1
            peer = listed[0]
            assert isinstance(peer, TrustPeer)
            assert peer.node_id == _PEER
            assert peer.label == "Pixel 8 (work)"
            assert peer.revoked is False
    finally:
        await fake.stop()


async def test_trust_revoke_success(socket_path: Path) -> None:
    peers = [{"node_id": _PEER, "label": "phone", "role": "dialer", "revoked": False}]
    fake = await _serve(FakeSidecar(peers=peers), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            result = await client.trust_revoke(_PEER)
            assert result.revoked_node_id == _PEER
            assert result.torn_down == 0
            assert peers[0]["revoked"] is True
    finally:
        await fake.stop()


async def test_rpc_error_carries_machine_code(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(peers=[]), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarRPCError) as excinfo:
                await client.trust_revoke("does-not-exist")
            assert excinfo.value.code == "not_paired"
            assert "no such peer" in str(excinfo.value)
    finally:
        await fake.stop()


async def test_unknown_method_raises_rpc_error(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarRPCError) as excinfo:
                await client.request("does.not.exist")
            assert excinfo.value.code == "unknown_method"
    finally:
        await fake.stop()


async def test_connect_to_absent_sidecar_raises_unavailable(socket_path: Path) -> None:
    async with SidecarClient(socket_path, connect_timeout=0.2) as client:
        with pytest.raises(SidecarUnavailableError):
            await client.connect()


async def test_connect_retries_until_sidecar_appears(socket_path: Path) -> None:
    fake = FakeSidecar()

    async def start_soon() -> None:
        await asyncio.sleep(0.2)
        await fake.start(socket_path)

    starter = asyncio.create_task(start_soon())
    try:
        async with SidecarClient(socket_path, connect_timeout=3.0) as client:
            hello = await client.connect()
            assert hello.role == "listen"
    finally:
        await starter
        await fake.stop()


async def test_request_reconnects_after_sidecar_restart(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(), socket_path)
    async with SidecarClient(socket_path, connect_timeout=3.0) as client:
        assert (await client.status()).bound is True
        # The sidecar dies and comes back on the same socket.
        await fake.stop()
        await asyncio.sleep(0.05)
        fake2 = await _serve(FakeSidecar(), socket_path)
        try:
            # A fresh request transparently reconnects and completes.
            assert (await client.status()).bound is True
        finally:
            await fake2.stop()


async def test_in_flight_request_fails_when_connection_drops(socket_path: Path) -> None:
    fake = FakeSidecar()
    fake.drop_methods.add("status")
    await fake.start(socket_path)
    try:
        # Disable reconnect so the dropped in-flight request surfaces the error
        # rather than being retried.
        async with SidecarClient(socket_path, reconnect=False) as client:
            await client.connect()
            with pytest.raises(SidecarUnavailableError):
                await client.status()
    finally:
        await fake.stop()


async def test_request_not_silently_resent_when_response_lost(socket_path: Path) -> None:
    # A mutating request whose bytes reached the sidecar, then the connection
    # dropped before the response, must NOT be transparently re-sent: the sidecar
    # may already have executed it. At-most-once for anything already on the wire.
    peers = [{"node_id": _PEER, "label": "phone", "role": "dialer", "revoked": False}]
    fake = FakeSidecar(peers=peers)
    fake.execute_then_drop.add("trust.revoke")
    await fake.start(socket_path)
    try:
        async with SidecarClient(socket_path, connect_timeout=1.0) as client:
            await client.connect()
            with pytest.raises(SidecarUnavailableError):
                await client.trust_revoke(_PEER)
            assert fake.received.count("trust.revoke") == 1
    finally:
        await fake.stop()


async def test_concurrent_requests_are_correlated(socket_path: Path) -> None:
    peers = [{"node_id": _PEER, "label": "phone", "role": "dialer", "revoked": False}]
    fake = await _serve(FakeSidecar(peers=peers), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            await client.connect()
            status, info, listed = await asyncio.gather(
                client.status(), client.node_info(), client.trust_list()
            )
            assert isinstance(status, Status)
            assert isinstance(info, NodeInfo)
            assert info.node_id == _NODE
            assert [p.node_id for p in listed] == [_PEER]
    finally:
        await fake.stop()


async def test_request_after_close_raises(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(), socket_path)
    try:
        client = SidecarClient(socket_path)
        await client.connect()
        await client.aclose()
        with pytest.raises(SidecarUnavailableError):
            await client.status()
    finally:
        await fake.stop()


async def test_request_timeout(socket_path: Path) -> None:
    fake = FakeSidecar()
    fake.stall_methods.add("status")
    await fake.start(socket_path)
    try:
        async with SidecarClient(socket_path, request_timeout=0.2) as client:
            await client.connect()
            with pytest.raises(SidecarTimeoutError):
                await client.status()
    finally:
        await fake.stop()


async def test_protocol_mismatch_raises(socket_path: Path) -> None:
    fake = FakeSidecar()
    fake.protocol_version = 2
    await fake.start(socket_path)
    try:
        async with SidecarClient(socket_path, protocol_max=1) as client:
            with pytest.raises(SidecarProtocolError):
                await client.connect()
    finally:
        await fake.stop()


async def test_events_are_delivered_to_subscribers(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            await client.connect()
            async with client.subscribe() as events:
                await fake.emit_event("peer.connected", {"node_id": _PEER, "direct": True})
                event = await asyncio.wait_for(events.__anext__(), timeout=2.0)
                assert isinstance(event, SidecarEvent)
                assert event.name == "peer.connected"
                assert event.data == {"node_id": _PEER, "direct": True}
    finally:
        await fake.stop()


async def test_open_tunnel_round_trips_bytes(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="dial"), socket_path)
    try:
        async with (
            SidecarClient(socket_path) as client,
            client.open_tunnel(_NODE) as tunnel,
        ):
            assert tunnel.direct is False
            await tunnel.send(b"GET /health HTTP/1.1\r\n\r\n")
            echoed = await asyncio.wait_for(
                tunnel.receive(len(b"GET /health HTTP/1.1\r\n\r\n")), timeout=2.0
            )
            assert echoed == b"GET /health HTTP/1.1\r\n\r\n"
    finally:
        await fake.stop()


async def test_open_tunnel_on_listener_raises(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarRPCError) as excinfo:
                async with client.open_tunnel(_NODE):
                    pass
            assert excinfo.value.code == "unknown_method"
    finally:
        await fake.stop()


class _RecordingWriter:
    """A minimal StreamWriter stand-in that records whether it was closed."""

    def __init__(self) -> None:
        self.closed = False

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        pass

    def is_closing(self) -> bool:
        return self.closed


async def test_send_drops_pending_future_on_cancellation() -> None:
    # A cancelled request (a barge-in) must not leave its correlation entry behind
    # in ``_pending`` (finding 13). With no reader loop, the future never resolves,
    # so the ``_send`` await hangs until the task is cancelled.
    client = SidecarClient("/nonexistent.sock")
    client._writer = _RecordingWriter()  # type: ignore[assignment]

    task = asyncio.create_task(client._send("status", None, None))
    await asyncio.sleep(0.05)
    assert client._pending, "the pending future should be registered while awaiting"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not client._pending, "a cancelled request must not leak a pending future"


async def test_do_open_tunnel_closes_writer_on_malformed_result() -> None:
    # A malformed ``tunnel.open`` result (a JSON array survives ``... or {}``)
    # fails validation with the writer still open. It must be closed (finding 7).
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"id":"0","ok":true,"result":[1,2,3]}\n')
    reader.feed_eof()
    writer = _RecordingWriter()

    async def opener() -> tuple[asyncio.StreamReader, _RecordingWriter]:
        return reader, writer

    client = SidecarClient("/nonexistent.sock", opener=opener)  # type: ignore[arg-type]
    with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError type varies
        await client._do_open_tunnel(_NODE, None)
    assert writer.closed, "a malformed tunnel.open result must not leak the socket"


async def test_do_open_tunnel_closes_writer_on_cancellation() -> None:
    # A barge-in cancellation mid-open must close the writer (finding 7). The
    # reader is never fed, so ``readline`` hangs until the task is cancelled.
    reader = asyncio.StreamReader()
    writer = _RecordingWriter()

    async def opener() -> tuple[asyncio.StreamReader, _RecordingWriter]:
        return reader, writer

    client = SidecarClient("/nonexistent.sock", opener=opener)  # type: ignore[arg-type]
    task = asyncio.create_task(client._do_open_tunnel(_NODE, None))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert writer.closed, "a cancelled tunnel open must not leak the socket"


async def test_attach_control_delivers_peer_and_passes_frames(socket_path: Path) -> None:
    from orchestrator import appctrl

    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            stream = await client.attach_control()
            # The verified peer NodeId is delivered once at attach time (tools.md 3.1).
            assert stream.peer_node_id == _PEER
            assert stream.direct is True
            # A length-prefixed appctrl frame crosses the passthrough verbatim.
            frame = appctrl.encode_tool_invoke(
                turn_id="t1",
                invocation_id="call_1",
                tool="set_timer",
                arguments={"duration_seconds": 60},
                risk="low",
                requires_confirmation=False,
                summary="Set a 60s timer",
            )
            await stream.send_frame(frame)
            echoed = await asyncio.wait_for(stream.recv_frame(), 1.0)
            assert echoed is not None
            message = appctrl.decode(echoed)
            assert message["type"] == appctrl.TOOL_INVOKE
            assert message["invocation_id"] == "call_1"
            await stream.aclose()
    finally:
        await fake.stop()


async def test_attach_control_rejected_by_a_dialer(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="dial"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarRPCError) as excinfo:
                await client.attach_control()
            assert excinfo.value.code == "unknown_method"
    finally:
        await fake.stop()


async def test_attach_control_waits_past_the_connect_timeout(socket_path: Path) -> None:
    # The control channel keeps one attach pending until a phone connects, so with
    # no timeout given the call outlasts the connect timeout instead of failing.
    fake = FakeSidecar(role="listen")
    fake.attach_hold = asyncio.Event()
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path, connect_timeout=0.1) as client:
            pending = asyncio.create_task(client.attach_control())
            await asyncio.sleep(0.3)
            assert not pending.done()

            fake.attach_hold.set()
            stream = await asyncio.wait_for(pending, 1.0)
            assert stream.peer_node_id == _PEER
            await stream.aclose()
    finally:
        await fake.stop()


async def test_attach_control_timeout_is_bounded_when_given(socket_path: Path) -> None:
    fake = FakeSidecar(role="listen")
    fake.stall_methods.add("control.attach")
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarUnavailableError):
                await client.attach_control(timeout=0.1)
    finally:
        await fake.stop()


async def test_attach_stream_sends_alpn_and_binds_peer(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            stream = await client.attach_stream("sotto/sync/1")
            try:
                # The ALPN rides the request; the verified peer is the device id.
                assert fake.attach_params == [{"alpn": "sotto/sync/1"}]
                assert stream.peer_device_id == _PEER
            finally:
                await stream.aclose()
            # The tool-control attach names its own plane too.
            control = await client.attach_control()
            await control.aclose()
            assert fake.attach_params[1] == {"alpn": "sotto/ctrl/1"}
    finally:
        await fake.stop()


async def test_attach_stream_refuses_a_stream_on_another_alpn(socket_path: Path) -> None:
    # A sidecar that hands the sync attach a tool-control stream must not have that
    # stream served as sync: the client closes it and says why.
    fake = FakeSidecar(role="listen")
    fake.attach_alpn_override = "sotto/ctrl/1"
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarAlpnMismatchError) as excinfo:
                await client.attach_stream("sotto/sync/1")
            assert excinfo.value.requested == "sotto/sync/1"
            assert excinfo.value.received == "sotto/ctrl/1"
            assert isinstance(excinfo.value, SidecarError)
            for _ in range(200):
                if fake.passthrough_closed:
                    break
                await asyncio.sleep(0.01)
            assert fake.passthrough_closed == 1, "the mismatched stream was left open"
    finally:
        await fake.stop()


async def test_attach_stream_refuses_a_reply_with_no_alpn(socket_path: Path) -> None:
    # A sidecar that predates the sync ALPN ignores the param and echoes nothing.
    fake = FakeSidecar(role="listen")
    fake.attach_legacy = True
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarAlpnMismatchError) as excinfo:
                await client.attach_stream("sotto/sync/1")
            assert excinfo.value.requested == "sotto/sync/1"
            assert excinfo.value.received is None
            for _ in range(200):
                if fake.passthrough_closed:
                    break
                await asyncio.sleep(0.01)
            assert fake.passthrough_closed == 1, "the mismatched stream was left open"
    finally:
        await fake.stop()


def _alpn_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "ERROR" and "alpn" in r.getMessage()
    ]


async def test_attach_control_with_an_echoed_alpn_logs_nothing(
    socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            stream = await client.attach_control()
            assert stream.peer_node_id == _PEER
            await stream.aclose()
        assert _alpn_errors(caplog) == []
    finally:
        await fake.stop()


async def test_attach_control_logs_once_for_a_sidecar_that_echoes_no_alpn(
    socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # An old sidecar still serves the tool channel, so the attach succeeds; the
    # log is the only signal, and it fires once per client, not per reconnect.
    fake = FakeSidecar(role="listen")
    fake.attach_legacy = True
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            for _ in range(2):
                stream = await client.attach_control()
                assert stream.peer_node_id == _PEER
                await stream.aclose()
        errors = _alpn_errors(caplog)
        assert len(errors) == 1
        assert "rebuild and restart the sidecar before the orchestrator" in errors[0]
        assert "sotto/ctrl/1" in errors[0]
    finally:
        await fake.stop()


async def test_attach_control_logs_once_and_serves_a_stream_on_another_alpn(
    socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Log only, like the no-echo case: the tool channel keeps serving what it gets.
    fake = FakeSidecar(role="listen")
    fake.attach_alpn_override = "sotto/sync/1"
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            for _ in range(2):
                stream = await client.attach_control()
                assert stream.peer_node_id == _PEER
                await stream.aclose()
        errors = _alpn_errors(caplog)
        assert len(errors) == 1
        assert "sotto/sync/1" in errors[0]
    finally:
        await fake.stop()


async def test_attach_stream_rejected_by_a_dialer(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="dial"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarRPCError) as excinfo:
                await client.attach_stream("sotto/sync/1")
            assert excinfo.value.code == "unknown_method"
    finally:
        await fake.stop()


async def test_attach_stream_timeout_is_bounded_when_given(socket_path: Path) -> None:
    fake = FakeSidecar(role="listen")
    fake.stall_methods.add("control.attach")
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            with pytest.raises(SidecarUnavailableError):
                await client.attach_stream("sotto/sync/1", timeout=0.1)
    finally:
        await fake.stop()


async def test_cancelling_a_pending_attach_stream_releases_its_socket(socket_path: Path) -> None:
    # An attach the caller abandons must close its socket, so the sidecar's waiter
    # sees the hang-up and never hands the next phone stream to nobody.
    fake = FakeSidecar(role="listen")
    fake.attach_hold = asyncio.Event()
    await _serve(fake, socket_path)
    # Held here so garbage collection cannot close the socket on the client's behalf.
    opened: list[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []

    async def opener() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        opened.append(await asyncio.open_unix_connection(str(socket_path)))
        return opened[-1]

    try:
        async with SidecarClient(socket_path, opener=opener) as client:
            pending = asyncio.create_task(client.attach_stream("sotto/sync/1"))
            for _ in range(200):
                if fake.attach_params:
                    break
                await asyncio.sleep(0.01)
            assert fake.attach_params, "the attach never reached the sidecar"

            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            for _ in range(200):
                if fake.attach_hangups:
                    break
                await asyncio.sleep(0.01)
            assert fake.attach_hangups == 1
    finally:
        for _, writer in opened:
            writer.close()
        await fake.stop()


async def test_attach_stream_keeps_its_write_side_open_while_waiting(socket_path: Path) -> None:
    # The sidecar reads a write half-close as the client leaving (transport.md 2.6),
    # so a long wait for a phone must not half-close the request side.
    fake = FakeSidecar(role="listen")
    fake.attach_hold = asyncio.Event()
    await _serve(fake, socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            pending = asyncio.create_task(client.attach_stream("sotto/sync/1"))
            await asyncio.sleep(0.5)
            assert fake.attach_hangups == 0
            assert not pending.done()

            fake.attach_hold.set()
            stream = await asyncio.wait_for(pending, 1.0)
            try:
                assert stream.peer_device_id == _PEER
                assert fake.attach_hangups == 0
            finally:
                await stream.aclose()
    finally:
        await fake.stop()


async def test_sync_stream_frames_round_trip(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with (
            SidecarClient(socket_path) as client,
            await client.attach_stream("sotto/sync/1") as stream,
        ):
            body = b'{"type":"hello","protocol":1}'
            await stream.send_frame(body)
            # The fake echoes the length-prefixed bytes straight back.
            assert await asyncio.wait_for(stream.recv_frame(), 1.0) == body
            await stream.send_frame(b"")
            assert await asyncio.wait_for(stream.recv_frame(), 1.0) == b""
    finally:
        await fake.stop()


async def test_sync_stream_recv_returns_none_at_clean_end(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            stream = await client.attach_stream("sotto/sync/1")
            stream._writer.write_eof()
            assert await asyncio.wait_for(stream.recv_frame(), 1.0) is None
            await stream.aclose()
    finally:
        await fake.stop()


async def test_sync_stream_rejects_oversize_frame(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with (
            SidecarClient(socket_path) as client,
            await client.attach_stream("sotto/sync/1") as stream,
        ):
            # Sending: refused before any byte is written.
            with pytest.raises(sync.FrameTooLargeError):
                await stream.send_frame(b"x" * (sync.MAX_SYNC_FRAME + 1))
            # Receiving: a header announcing more than the maximum is refused
            # without allocating the body. The fake echoes the raw header back.
            stream._writer.write((sync.MAX_SYNC_FRAME + 1).to_bytes(4, "big"))
            await stream._writer.drain()
            with pytest.raises(sync.FrameTooLargeError):
                await asyncio.wait_for(stream.recv_frame(), 1.0)
    finally:
        await fake.stop()


async def test_own_device_id_is_the_sidecar_node_id(socket_path: Path) -> None:
    fake = await _serve(FakeSidecar(role="listen"), socket_path)
    try:
        async with SidecarClient(socket_path) as client:
            assert await client.own_device_id() == _NODE
    finally:
        await fake.stop()
