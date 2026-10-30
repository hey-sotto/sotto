# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Phase 0 data-plane integration: real sidecars bridging to the real orchestrator.

This is the ``test:ci`` slice for issue #12. Where ``test_golden_path_transport``
exercises the orchestrator's :class:`SidecarClient` against an in-process fake
sidecar, this test drives the **real** ``sotto-sidecar`` binary end to end: a
listen-mode sidecar bridged to a live orchestrator on loopback, and a dial-mode
sidecar that trusts the listener's NodeId. The dialer opens a raw iroh tunnel by
public key and speaks ordinary HTTP/1.1 (and SSE) over it, proving the transport
carries the orchestrator's OpenAI-compatible surface as opaque bytes with no
framing of its own (transport.md sections 2.2 and 9.1, api.md sections 5 to 8).

The topology, built once per module:

- the orchestrator, run in-process by uvicorn on ``127.0.0.1:<port>`` with a
  deterministic scripted model client, so no GPU or network model is needed;
- a listener sidecar with ``--backend 127.0.0.1:<port>`` and the trusted dialer
  on its allowlist;
- a trusted dialer sidecar (mutually trusts the listener);
- an untrusted dialer sidecar that trusts the listener but is absent from the
  listener's allowlist (the negative case).

Trust is seeded directly into each sidecar's ``trust.json`` (the full QR plus SAS
pairing flow is #13); the sidecar reads the store at startup, so each daemon is
launched once to mint and learn its NodeId, stopped, seeded, and relaunched. The
relay is disabled so the whole exchange stays on loopback with no external
network. The real two-real-sidecar slice over live NAT and cellular is
``test:manual`` / ``test:hardware`` and tracked separately (transport.md 9.1
steps 6 to 8, issue #14).

The sidecar binary is located via ``SOTTO_SIDECAR_BIN`` or a prebuilt
``sidecar/target`` artifact; when neither is present the module skips, so the
default orchestrator gate (which builds no Rust) stays green while the dedicated
``Data-plane integration`` CI job builds the binary and runs it for real.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn

from orchestrator import __version__
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.sidecar import DataTunnel, SidecarClient, SidecarRPCError

pytestmark = pytest.mark.integration

# A scripted reply long enough to stream as several SSE content chunks, so the
# passthrough assertion can require more than one ``data:`` frame before [DONE].
_REPLY_TEXT = "Hello there, this is a streamed reply over the private link."
_REPLY_CHUNK = 8

# The orchestrator's compact health body, byte-for-byte, as Starlette serializes a
# dict response (no spaces between separators). The version is the live package
# version so the assertion tracks a bump automatically.
_HEALTH_BODY = json.dumps({"status": "ok", "version": __version__}, separators=(",", ":")).encode()


# --- locating the sidecar binary -------------------------------------------


def _sidecar_binary() -> str:
    """Return the ``sotto-sidecar`` binary path, or skip if it is not built.

    Resolution order: the ``SOTTO_SIDECAR_BIN`` override, then a prebuilt release
    or debug artifact under ``sidecar/target``. The default orchestrator CI job
    builds no Rust, so it hits the skip; the dedicated integration job sets the
    override.

    Returns:
        The absolute path to an executable ``sotto-sidecar``.
    """
    override = os.environ.get("SOTTO_SIDECAR_BIN")
    repo_root = Path(__file__).resolve().parents[3]
    candidates = [Path(override)] if override else []
    candidates += [
        repo_root / "sidecar" / "target" / "release" / "sotto-sidecar",
        repo_root / "sidecar" / "target" / "debug" / "sotto-sidecar",
    ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    pytest.skip(
        "sotto-sidecar binary not found; set SOTTO_SIDECAR_BIN or run "
        "`cargo build` in sidecar/ to exercise the data-plane integration"
    )


# --- in-process orchestrator -----------------------------------------------


class _OrchestratorServer:
    """The real orchestrator served by uvicorn on an ephemeral loopback port.

    Runs in a daemon thread with its own event loop so the sidecar can bridge to
    it over TCP while the test drives the tunnel on the pytest event loop. The
    model backend is overridden with a stateless scripted client, so a completion
    streams deterministically without a real model.
    """

    def __init__(self) -> None:
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            lifespan="off",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self.port = 0

    def start(self) -> None:
        """Start the server thread and block until it is accepting connections.

        On any failure it unwinds its own side effects (the override and the
        thread) so a caller that never reaches teardown cannot leak the model
        override onto the shared app.
        """
        # A stateless scripted reply: every completion streams the same chunked
        # text, so repeated turns across tests each yield multiple SSE frames.
        app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
            matcher=lambda _request: ScriptedStep(text=_REPLY_TEXT, chunk_size=_REPLY_CHUNK)
        )
        try:
            self._thread.start()
            deadline = time.monotonic() + 20.0
            while not self._server.started:
                if time.monotonic() >= deadline:
                    raise RuntimeError("orchestrator did not start in time")
                time.sleep(0.02)
            self.port = self._server.servers[0].sockets[0].getsockname()[1]
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Ask the server to exit, join the thread if running, drop the override."""
        self._server.should_exit = True
        if self._thread.is_alive():
            self._thread.join(timeout=10.0)
        app.dependency_overrides.pop(get_model_client, None)


# --- sidecar process management ---------------------------------------------


def _child_env() -> dict[str, str]:
    """Return a child environment with SOTTO_* stripped and logging quieted.

    The test passes every setting as an explicit flag, so an inherited ``SOTTO_*``
    variable (a trust-store path, a backend, a relay URL) must not leak in and
    override it. ``RUST_LOG=off`` keeps stdout to just the ``node_id`` line.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("SOTTO_")}
    env["RUST_LOG"] = "off"
    return env


def _read_node_id(proc: subprocess.Popen[str], *, timeout: float = 20.0) -> str:
    """Read the ``node_id <hex>`` line the sidecar prints once its endpoint binds.

    Arguments:
        proc: The running sidecar process, with a text-mode stdout pipe.
        timeout: Seconds to wait for the line before failing.

    Returns:
        The sidecar's NodeId, lowercase hex.
    """
    result: queue.Queue[str | None] = queue.Queue()

    def scan() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            if line.startswith("node_id "):
                result.put(line.strip().split(" ", 1)[1])
                return
        result.put(None)

    threading.Thread(target=scan, daemon=True).start()
    try:
        node_id = result.get(timeout=timeout)
    except queue.Empty:
        raise RuntimeError("sidecar did not report a node_id in time") from None
    if node_id is None:
        raise RuntimeError("sidecar exited before reporting a node_id")
    return node_id


@dataclass
class _SidecarSpec:
    """Launch parameters for one sidecar instance.

    Arguments:
        role: ``listen`` or ``dial``.
        state_dir: The per-node state directory (holds ``node.key``/``trust.json``).
        socket_path: The control socket path clients connect to.
        config_path: The shared offline (relay-disabled) TOML config.
        backend: The ``host:port`` a listener bridges accepted tunnels to, if any.
    """

    role: str
    state_dir: Path
    socket_path: Path
    config_path: Path
    backend: str | None


class _Sidecar:
    """A single ``sotto-sidecar`` subprocess with a stable, learned NodeId.

    The daemon reads its trust store only at startup, so the lifecycle is: launch
    once to mint and learn the NodeId, stop, seed ``trust.json``, relaunch. The
    key file persists, so the NodeId is identical across the restart.
    """

    def __init__(self, binary: str, spec: _SidecarSpec) -> None:
        self._binary = binary
        self._spec = spec
        self._proc: subprocess.Popen[str] | None = None
        self.node_id = ""

    def _launch(self) -> str:
        args = [
            self._binary,
            self._spec.role,
            "--socket",
            str(self._spec.socket_path),
            "--state-dir",
            str(self._spec.state_dir),
            "--config",
            str(self._spec.config_path),
        ]
        if self._spec.backend is not None:
            args += ["--backend", self._spec.backend]
        self._proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=_child_env(),
        )
        return _read_node_id(self._proc)

    def mint_identity(self) -> None:
        """Launch once to generate the key and learn the NodeId, then stop."""
        self.node_id = self._launch()
        self.stop()

    def start(self) -> None:
        """Relaunch with the seeded trust store in place; assert a stable NodeId."""
        node_id = self._launch()
        if self.node_id and node_id != self.node_id:
            raise RuntimeError(
                f"sidecar NodeId changed across restart: {self.node_id} -> {node_id}"
            )
        self.node_id = node_id

    def seed_trust(self, peers: list[tuple[str, str]]) -> None:
        """Write ``trust.json`` admitting the given peers before (re)launch.

        Arguments:
            peers: ``(node_id, role)`` pairs to add to this node's allowlist,
                where ``role`` is the peer's role (``dialer`` or ``listener``).
        """
        doc = {
            "version": 1,
            "peers": [
                {
                    "node_id": node_id,
                    "label": "integration",
                    "role": role,
                    "added_at": 1,
                    "added_via": "test-seed",
                    "revoked": False,
                    "revoked_at": None,
                }
                for node_id, role in sorted(peers)
            ],
        }
        (self._spec.state_dir / "trust.json").write_text(json.dumps(doc))

    def stop(self) -> None:
        """Terminate the process if it is running."""
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=10.0)
        self._proc = None


# --- synchronous control RPC (setup only) ----------------------------------


def _sync_node_addr(socket_path: Path, *, timeout: float = 10.0) -> list[str]:
    """Read a listener's advertised direct addresses over its control socket.

    A blocking helper used only during harness setup (the tests use the async
    :class:`SidecarClient`). Sends ``hello`` then ``node.info`` and returns the
    ``direct_addresses`` list.

    Arguments:
        socket_path: The listener's control socket path.
        timeout: Seconds to wait for the socket to become connectable.

    Returns:
        The advertised direct addresses (host:port strings).
    """
    deadline = time.monotonic() + timeout
    conn: socket.socket | None = None
    while True:
        try:
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.settimeout(max(0.1, deadline - time.monotonic()))
            conn.connect(str(socket_path))
            break
        except OSError:
            if conn is not None:
                conn.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)

    def call(stream, rid: str, method: str) -> dict[str, object]:
        stream.write((json.dumps({"id": rid, "method": method, "params": {}}) + "\n").encode())
        stream.flush()
        # The control connection multiplexes server-to-client events onto the same
        # socket, so skip any event frame and correlate the response by id.
        while True:
            message = json.loads(stream.readline())
            if message.get("id") == rid:
                return message

    with conn, conn.makefile("rwb") as stream:
        call(stream, "1", "hello")
        response = call(stream, "2", "node.info")
        return response["result"]["node_addr"]["direct_addresses"]


def _loopback_hint(node_id: str, direct_addresses: list[str]) -> dict[str, object]:
    """Build a dial hint that reaches a listener bound on all interfaces.

    The CLI binds the endpoint on ``0.0.0.0``, and ``node.info`` advertises the
    addresses the endpoint discovered (its interface IPs, for example
    ``192.168.1.20:<port>``, plus IPv6 forms), never the wildcard (#374). Rewrite
    every IPv4 address to loopback on the same port and drop IPv6, so an offline,
    relay-disabled dial reaches the listener at ``127.0.0.1``. Dialing the
    interface IPs instead would make the test depend on the host's firewall: a
    host that drops inbound UDP on its LAN address (the Mac mini's pf rules)
    times every dial out.

    Arguments:
        node_id: The listener's NodeId.
        direct_addresses: The addresses from the listener's ``node.info``.

    Returns:
        A NodeAddr mapping suitable as the ``node_addr`` hint to ``tunnel.open``.
    """
    fixed: list[str] = []
    for address in direct_addresses:
        host, sep, port = address.rpartition(":")
        if not sep:
            continue
        host = host.strip("[]")
        if ":" in host:  # an IPv6 literal; loopback IPv4 is enough offline
            continue
        loopback = f"127.0.0.1:{port}"
        if loopback not in fixed:
            fixed.append(loopback)
    return {"node_id": node_id, "direct_addresses": fixed, "relay_url": None}


# --- the module harness -----------------------------------------------------


@dataclass
class _Harness:
    """The running topology shared by the data-plane tests.

    Arguments:
        listener_sock: The listener's control socket path.
        trusted_sock: The trusted dialer's control socket path.
        untrusted_sock: The untrusted dialer's control socket path.
        listener_id: The listener's NodeId.
        trusted_id: The trusted dialer's NodeId.
        node_addr: The dial hint that reaches the listener on loopback.
    """

    listener_sock: Path
    trusted_sock: Path
    untrusted_sock: Path
    listener_id: str
    trusted_id: str
    node_addr: dict[str, object]


@pytest.fixture(scope="module")
def harness() -> Iterator[_Harness]:
    """Stand up the orchestrator and three real sidecars, wired and trusted.

    Built once for the module: the identities are minted, the trust stores seeded
    (listener admits only the trusted dialer; both dialers trust the listener),
    and every daemon relaunched against the seeded stores.
    """
    binary = _sidecar_binary()
    workdir = Path(tempfile.mkdtemp(prefix="sotto-dataplane-"))
    config_path = workdir / "offline.toml"
    config_path.write_text('[relay]\nmode = "disabled"\n')

    def make(role: str, name: str, backend: str | None = None) -> _Sidecar:
        state_dir = workdir / name
        state_dir.mkdir()
        return _Sidecar(
            binary,
            _SidecarSpec(
                role=role,
                state_dir=state_dir,
                socket_path=workdir / f"{name}.sock",
                config_path=config_path,
                backend=backend,
            ),
        )

    # Every step that mutates global or OS state (the model override, the server
    # thread, the sidecar subprocesses) lives inside the try so the finally always
    # unwinds it, even when setup fails partway. In particular the model override
    # on the shared app must never survive into another test module.
    orchestrator = _OrchestratorServer()
    sidecars: list[_Sidecar] = []
    try:
        orchestrator.start()
        listener = make("listen", "listener", backend=f"127.0.0.1:{orchestrator.port}")
        trusted = make("dial", "trusted")
        untrusted = make("dial", "untrusted")
        sidecars = [listener, trusted, untrusted]

        for sidecar in sidecars:
            sidecar.mint_identity()

        # The listener's allowlist is the whole authentication system: only the
        # trusted dialer is admitted. Both dialers trust the listener so their
        # dials reach its accept-time check rather than failing locally.
        listener.seed_trust([(trusted.node_id, "dialer")])
        trusted.seed_trust([(listener.node_id, "listener")])
        untrusted.seed_trust([(listener.node_id, "listener")])

        for sidecar in sidecars:
            sidecar.start()

        node_addr = _loopback_hint(listener.node_id, _sync_node_addr(listener._spec.socket_path))
        yield _Harness(
            listener_sock=listener._spec.socket_path,
            trusted_sock=trusted._spec.socket_path,
            untrusted_sock=untrusted._spec.socket_path,
            listener_id=listener.node_id,
            trusted_id=trusted.node_id,
            node_addr=node_addr,
        )
    finally:
        for sidecar in sidecars:
            sidecar.stop()
        orchestrator.stop()


# --- helpers for driving HTTP over a tunnel --------------------------------


async def _http_over_tunnel(tunnel: DataTunnel, request: bytes, *, timeout: float = 15.0) -> bytes:
    """Send a raw HTTP request over the tunnel and read the full response.

    The request carries ``Connection: close`` so the orchestrator closes after
    responding, giving a clean end-of-stream to read to.

    Arguments:
        tunnel: The open data tunnel.
        request: The full HTTP request bytes.
        timeout: Overall deadline for the exchange.

    Returns:
        Every response byte until end of stream.
    """

    async def _exchange() -> bytes:
        await tunnel.send(request)
        chunks = bytearray()
        while True:
            chunk = await tunnel.receive()
            if not chunk:
                break
            chunks += chunk
        return bytes(chunks)

    return await asyncio.wait_for(_exchange(), timeout)


def _data_payloads(raw: bytes) -> list[str]:
    """Extract SSE ``data:`` payloads, in order, from a raw HTTP/1.1 response.

    The body is chunked transfer-encoded, but each small SSE event lands intact,
    so scanning lines for the ``data:`` prefix recovers the payload sequence
    without decoding the chunk framing.

    Arguments:
        raw: The full raw response bytes.

    Returns:
        The ordered ``data:`` payloads.
    """
    payloads: list[str] = []
    for line in raw.decode("utf-8", "replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("data:"):
            payloads.append(stripped[len("data:") :].strip())
    return payloads


# --- the acceptance-criteria tests -----------------------------------------


async def test_health_round_trips_through_the_real_orchestrator(harness: _Harness) -> None:
    """A GET /health over the raw tunnel returns the orchestrator's exact body."""
    async with (
        SidecarClient(harness.trusted_sock) as dialer,
        dialer.open_tunnel(harness.listener_id, harness.node_addr) as tunnel,
    ):
        raw = await _http_over_tunnel(
            tunnel, b"GET /health HTTP/1.1\r\nHost: sotto\r\nConnection: close\r\n\r\n"
        )

    status_line, _, body = raw.partition(b"\r\n")
    assert status_line == b"HTTP/1.1 200 OK", raw
    assert raw.endswith(_HEALTH_BODY), raw
    assert body.endswith(_HEALTH_BODY)


async def test_streaming_completion_passes_through_untouched(harness: _Harness) -> None:
    """A streamed completion arrives as ordered data: chunks ending in [DONE]."""
    payload = json.dumps(
        {
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        }
    ).encode()
    request = (
        b"POST /v1/chat/completions HTTP/1.1\r\n"
        b"Host: sotto\r\n"
        b"Content-Type: application/json\r\n"
        b"Connection: close\r\n"
        b"Content-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
    )

    async with (
        SidecarClient(harness.trusted_sock) as dialer,
        dialer.open_tunnel(harness.listener_id, harness.node_addr) as tunnel,
    ):
        raw = await _http_over_tunnel(tunnel, request)

    assert raw.startswith(b"HTTP/1.1 200 OK"), raw
    assert b"text/event-stream" in raw, raw
    payloads = _data_payloads(raw)
    assert payloads.count("[DONE]") == 1, payloads
    done_index = payloads.index("[DONE]")
    # At least two content/role frames must precede the terminator, proving the
    # sidecar streamed rather than buffering the whole SSE body (transport 9.1.5).
    assert done_index >= 2, payloads
    for payload_text in payloads[:done_index]:
        assert payload_text != "[DONE]"
        json.loads(payload_text)  # every pre-terminator frame is a valid chunk


async def test_listener_auto_bridges_trusted_tunnel_and_hides_tunnel_open(
    harness: _Harness,
) -> None:
    """The listener announces and bridges a trusted tunnel and offers no tunnel.open."""
    async with SidecarClient(harness.listener_sock) as listener_client:
        await listener_client.connect()
        async with (
            listener_client.subscribe() as events,
            SidecarClient(harness.trusted_sock) as dialer,
            dialer.open_tunnel(harness.listener_id, harness.node_addr) as tunnel,
        ):
            # Bytes reach the orchestrator on 127.0.0.1:<port>, proving the
            # inbound tunnel is auto-bridged to the loopback backend.
            raw = await _http_over_tunnel(
                tunnel,
                b"GET /health HTTP/1.1\r\nHost: sotto\r\nConnection: close\r\n\r\n",
            )
            assert raw.endswith(_HEALTH_BODY), raw

            accepted = await _await_event(events, "tunnel.accepted", timeout=5.0)
            assert accepted["node_id"] == harness.trusted_id

        # The listener exposes no tunnel.open: calling it is an unknown_method
        # (the sidecar rejects the dialer-only method before any dial).
        with pytest.raises(SidecarRPCError) as excinfo:
            async with listener_client.open_tunnel(harness.listener_id, harness.node_addr):
                pass
        assert excinfo.value.code == "unknown_method"


async def test_unpaired_dialer_is_rejected_with_no_acceptance(harness: _Harness) -> None:
    """An unallowlisted dialer is refused peer_not_allowed and announced to no one."""
    async with SidecarClient(harness.listener_sock) as listener_client:
        await listener_client.connect()
        async with listener_client.subscribe() as events:
            async with SidecarClient(harness.untrusted_sock) as dialer:
                with pytest.raises(SidecarRPCError) as excinfo:
                    async with dialer.open_tunnel(harness.listener_id, harness.node_addr):
                        pass
            assert excinfo.value.code == "peer_not_allowed"

            with pytest.raises(TimeoutError):
                await _await_event(events, "tunnel.accepted", timeout=0.5)


async def test_peer_connected_exposes_direct_boolean(harness: _Harness) -> None:
    """The peer.connected event carries a direct boolean for link diagnostics."""
    async with SidecarClient(harness.listener_sock) as listener_client:
        await listener_client.connect()
        async with (
            listener_client.subscribe() as events,
            SidecarClient(harness.trusted_sock) as dialer,
            dialer.open_tunnel(harness.listener_id, harness.node_addr),
        ):
            connected = await _await_event(events, "peer.connected", timeout=5.0)

    assert connected["node_id"] == harness.trusted_id
    assert isinstance(connected["direct"], bool)
    # The relay is disabled in this harness, so every path is an IP path and the
    # connection is direct. This holds even when iroh's per-peer path selection
    # sits on an earlier connection from this dialer, which is the case that once
    # made this read false on a multi-homed host. There the dialer reaches the
    # listener on another interface address that it learned from the listener's
    # NAT-traversal candidates on an earlier connection (not from node.info or the
    # loopback hint), so the new connection's path differs from the selected one.
    assert connected["direct"] is True


async def _await_event(
    subscription: AsyncIterator, name: str, *, timeout: float
) -> dict[str, object]:
    """Wait for the next event with the given name, or time out.

    Arguments:
        subscription: An event subscription from ``SidecarClient.subscribe``.
        name: The event name to wait for.
        timeout: Seconds to wait before raising ``TimeoutError``.

    Returns:
        The matching event's data mapping.
    """

    async def _next() -> dict[str, object]:
        async for event in subscription:
            if event.name == name:
                return event.data
        raise TimeoutError

    return await asyncio.wait_for(_next(), timeout)
