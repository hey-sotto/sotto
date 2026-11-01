# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The sync acceptor: phone ``sotto/sync/1`` streams served from the lifespan.

Every test runs a real :class:`~orchestrator.sidecar.SidecarClient` against a fake
listener sidecar on a temp Unix socket. The fake answers ``hello`` with the Mac's
endpoint id and parks each ``control.attach {"alpn": "sotto/sync/1"}`` until a test
"phone" claims it; the claimed connection's server end is then the phone's side of
the stream, so the frames cross a real socket exactly as they do through the
sidecar's passthrough.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from orchestrator import crypto, panic, sync
from orchestrator.sidecar import SidecarClient
from orchestrator.store import InMemoryChatStore
from orchestrator.sync import Change, tool_toggle_id
from orchestrator.sync_acceptor import SyncAcceptor
from orchestrator.sync_engine import SyncHub
from orchestrator.sync_store import InMemorySyncStore

MAC = "bb" * 32
PHONE = "aa" * 32
OTHER_PHONE = "cc" * 32
WAIT_S = 5.0


class Phone:
    """The phone's end of one attached sync stream (the fake sidecar's server side)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Wrap the claimed connection."""
        self._reader = reader
        self._writer = writer

    async def send(self, message: dict[str, Any]) -> None:
        """Write one sync message as a length-prefixed frame."""
        await sync.write_frame(self._writer, json.dumps(message).encode())

    async def recv(self) -> dict[str, Any] | None:
        """Read one message, or None once the Mac has closed the stream."""
        try:
            payload = await asyncio.wait_for(sync.read_frame(self._reader), WAIT_S)
        except (ConnectionError, asyncio.IncompleteReadError):
            return None
        return None if payload is None else json.loads(payload)

    async def recv_type(self, type_: str) -> dict[str, Any]:
        """Read until a message of one type arrives."""
        while (message := await self.recv()) is not None:
            if message["type"] == type_:
                return message
        raise AssertionError(f"the stream closed before a {type_} arrived")

    async def hello(self, *, epoch: str | None = None, cursor: int = 0) -> dict[str, Any]:
        """Send ``hello`` and return the ``hello_ack``."""
        await self.send(
            {
                "type": "hello",
                "protocol_version": 1,
                "device_id": "claimed",
                "epoch": epoch,
                "cursor": cursor,
            }
        )
        ack = await self.recv()
        assert ack is not None, "the Mac closed the stream instead of answering hello"
        return ack

    def close(self) -> None:
        """Hang up, as the sidecar does when the phone's QUIC stream ends."""
        self._writer.close()


@dataclass
class _Parked:
    """One ``control.attach`` the fake holds until a phone claims it."""

    rid: object
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    watcher: asyncio.Task[None]


class FakeSyncSidecar:
    """A listener sidecar that hands parked ``control.attach`` calls to test phones."""

    def __init__(self) -> None:
        """Start with no server and no parked attaches."""
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._parked: asyncio.Queue[_Parked] = asyncio.Queue()
        self._released: set[asyncio.Event] = set()
        self.attach_params: list[dict[str, Any]] = []
        # Parked attaches whose client hung up before a phone claimed them.
        self.hangups = 0
        # When True, hello is read and never answered (a wedged sidecar).
        self.stall_hello = False
        # The ALPN a claimed attach echoes; None leaves the field out, as a sidecar
        # that predates the sync ALPN does.
        self.reply_alpn: str | None = sync.SYNC_ALPN

    async def start(self, path: Path) -> None:
        """Listen on ``path``."""
        if path.exists():
            path.unlink()
        self._server = await asyncio.start_unix_server(self._handle, path=str(path))

    async def stop(self) -> None:
        """Drop every connection (parked attaches included) and stop listening."""
        for released in list(self._released):
            released.set()
        for writer in list(self._writers):
            writer.close()
        self._writers.clear()
        self._parked = asyncio.Queue()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def phone(self, peer: str = PHONE) -> Phone:
        """Hand the next parked sync attach a phone stream from ``peer``."""
        while True:
            parked = await asyncio.wait_for(self._parked.get(), WAIT_S)
            if parked.watcher.done():
                continue  # Its client left; the real sidecar skips it the same way.
            parked.watcher.cancel()
            await asyncio.gather(parked.watcher, return_exceptions=True)
            rid, reader, writer = parked.rid, parked.reader, parked.writer
            result: dict[str, Any] = {"node_id": peer, "direct": True}
            if self.reply_alpn is not None:
                result["alpn"] = self.reply_alpn
            reply = {"id": rid, "ok": True, "result": result}
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
            return Phone(reader, writer)

    async def _watch(self, reader: asyncio.StreamReader) -> None:
        """Count a parked attach whose client closed its socket."""
        if not await reader.read(1):
            self.hangups += 1

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        released = asyncio.Event()
        try:
            while raw := await reader.readline():
                request = json.loads(raw)
                rid = request.get("id")
                if request.get("method") == "hello":
                    if self.stall_hello:
                        continue
                    result = {
                        "protocol_version": 1,
                        "role": "listen",
                        "node_id": MAC,
                        "sidecar_version": "0.1.0",
                        "tcp_port": 0,
                    }
                    writer.write(
                        (json.dumps({"id": rid, "ok": True, "result": result}) + "\n").encode()
                    )
                    await writer.drain()
                    continue
                if request.get("method") == "control.attach":
                    self.attach_params.append(request.get("params") or {})
                    self._released.add(released)
                    # Nothing is sent on an attach before its reply, so a read here
                    # only ever sees the client hang up.
                    watcher = asyncio.create_task(self._watch(reader))
                    await self._parked.put(_Parked(rid, reader, writer, watcher))
                    # The connection now belongs to whichever phone claims it.
                    await released.wait()
                    return
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._released.discard(released)
            self._writers.discard(writer)
            writer.close()


@pytest.fixture
def socket_path() -> Iterator[Path]:
    """A short temp socket path (the OS caps a Unix socket path's length)."""
    directory = Path(tempfile.mkdtemp(dir="/tmp"))
    yield directory / "s.sock"
    for child in directory.iterdir():
        child.unlink()
    directory.rmdir()


@pytest.fixture(autouse=True)
def _unlocked() -> Iterator[None]:
    """Start and end every test unlocked, with no panic callbacks registered."""
    panic.reset_for_test()
    crypto.reset_for_test()
    yield
    panic.reset_for_test()
    crypto.reset_for_test()


@pytest.fixture
async def sidecar(socket_path: Path) -> AsyncIterator[FakeSyncSidecar]:
    """A running fake sidecar."""
    fake = FakeSyncSidecar()
    await fake.start(socket_path)
    yield fake
    await fake.stop()


def _acceptor(
    socket_path: Path,
    *,
    sync_store: InMemorySyncStore | None = None,
    chat_store: InMemoryChatStore | None = None,
) -> SyncAcceptor:
    """An acceptor over in-memory stores, retrying fast enough for a test."""
    log = sync_store if sync_store is not None else InMemorySyncStore()
    holder: dict[str, SyncAcceptor] = {}

    async def project(change: Change) -> None:
        await holder["acceptor"].project(change)

    hub = SyncHub(log, on_applied=project)
    acceptor = SyncAcceptor(
        lambda: SidecarClient(socket_path, connect_timeout=0.2),
        log,
        hub,
        chat_store if chat_store is not None else InMemoryChatStore(),
        retry_initial=0.02,
        retry_max=0.1,
        lock_poll=0.02,
    )
    holder["acceptor"] = acceptor
    return acceptor


def _toggle(scope: str, tool: str, *, updated_by: str = PHONE, enabled: bool = True) -> Change:
    """A ``tool_toggle`` upsert."""
    return Change(
        entity="tool_toggle",
        id=tool_toggle_id(scope, tool),
        op="upsert",
        updated_at=1_790_000_000_123,
        updated_by=updated_by,
        fields={"tool_id": tool, "scope": scope, "enabled": enabled, "confirm": "default"},
    )


async def _until(predicate: Any, what: str) -> None:
    """Wait (bounded) for a condition the loop reaches asynchronously."""
    for _ in range(int(WAIT_S / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


async def test_acceptor_serves_each_attached_stream(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """Each phone stream gets its own session, and a push from one reaches the other."""
    log = InMemorySyncStore()
    acceptor = _acceptor(socket_path, sync_store=log)
    await acceptor.start()
    try:
        first = await sidecar.phone(PHONE)
        ack = await first.hello()
        assert ack["type"] == "hello_ack"
        assert ack["device_id"] == MAC

        second = await sidecar.phone(OTHER_PHONE)
        second_ack = await second.hello(epoch=log.epoch(), cursor=log.head())
        assert second_ack["full_resync"] is False

        # The acceptor asked for the sync plane, never the tool-control one.
        assert all(params == {"alpn": sync.SYNC_ALPN} for params in sidecar.attach_params)
        # It keeps attaching: a third attach is already waiting for the next phone.
        await _until(lambda: len(sidecar.attach_params) >= 3, "the next attach")

        await first.send({"type": "push", "changes": [_toggle("global", "web_search").to_wire()]})
        push_ack = await first.recv_type("push_ack")
        assert push_ack["results"][0]["status"] == "applied"
        live = await second.recv_type("batch")
        assert [change["id"] for change in live["changes"]] == ["tool:global:web_search"]
    finally:
        await acceptor.aclose()


async def test_a_live_phone_push_projects_tool_policy(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """A toggle a phone pushes lands on the Mac's ``tool_policy`` row, not just the log."""
    chat = InMemoryChatStore()
    acceptor = _acceptor(socket_path, chat_store=chat)
    await acceptor.start()
    try:
        phone = await sidecar.phone(PHONE)
        await phone.hello()
        await phone.send({"type": "push", "changes": [_toggle("global", "web_search").to_wire()]})
        assert (await phone.recv_type("push_ack"))["results"][0]["status"] == "applied"

        row = chat.get_tool_policy("web_search", "global", None)
        assert row is not None
        assert row.enabled is True
    finally:
        await acceptor.aclose()


async def test_a_published_change_projects_once_the_device_id_is_known(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """A Mac-side publish runs the projection with the Mac's own device id."""
    chat = InMemoryChatStore()
    acceptor = _acceptor(socket_path, chat_store=chat)
    await acceptor.start()
    try:
        await (await sidecar.phone(PHONE)).hello()  # Served only after startup.
        assert acceptor.mac_device_id == MAC
        await acceptor.hub.publish(_toggle("global", "web_search", updated_by=MAC))
        assert chat.get_tool_policy("web_search", "global", None) is not None
    finally:
        await acceptor.aclose()


async def test_acceptor_reattaches_after_sidecar_restart(
    sidecar: FakeSyncSidecar, socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A sidecar that goes away and comes back is attached to again on its own."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        phone = await sidecar.phone(PHONE)
        await phone.hello()

        with caplog.at_level(logging.DEBUG, logger="orchestrator"):
            await sidecar.stop()
            assert await phone.recv() is None
            await _until(lambda: acceptor.live_sessions == 0, "the session to end")
            await asyncio.sleep(0.2)  # A few failed attaches while it is down.
            await sidecar.start(socket_path)

            again = await sidecar.phone(PHONE)
            ack = await again.hello()
        assert ack["type"] == "hello_ack"
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    finally:
        await acceptor.aclose()


async def test_acceptor_waits_for_a_sidecar_that_starts_late(socket_path: Path) -> None:
    """launchd does not order agents: the acceptor retries until the sidecar answers."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    fake = FakeSyncSidecar()
    try:
        await asyncio.sleep(0.5)  # Well past the client's own connect budget.
        assert acceptor.mac_device_id is None
        await fake.start(socket_path)
        phone = await fake.phone(PHONE)
        assert (await phone.hello())["device_id"] == MAC
    finally:
        await acceptor.aclose()
        await fake.stop()


async def test_session_end_on_stream_close_is_clean(
    sidecar: FakeSyncSidecar, socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A phone hanging up ends its session quietly, and the next phone is served."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        phone = await sidecar.phone(PHONE)
        await phone.hello()
        assert len(acceptor.hub.sessions) == 1

        with caplog.at_level(logging.DEBUG, logger="orchestrator"):
            phone.close()
            await _until(lambda: acceptor.live_sessions == 0, "the session to end")
        assert acceptor.hub.sessions == ()
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

        again = await sidecar.phone(PHONE)
        assert (await again.hello())["type"] == "hello_ack"
    finally:
        await acceptor.aclose()


async def test_a_stream_that_breaks_mid_frame_ends_without_an_error(
    sidecar: FakeSyncSidecar, socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A stream cut inside a frame is a lost peer, not an internal fault."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        phone = await sidecar.phone(PHONE)
        await phone.hello()

        with caplog.at_level(logging.DEBUG, logger="orchestrator"):
            phone._writer.write((100).to_bytes(4, "big") + b"{")
            await phone._writer.drain()
            phone.close()
            await _until(lambda: acceptor.live_sessions == 0, "the session to end")
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    finally:
        await acceptor.aclose()


async def test_locked_acceptor_refuses_hello(sidecar: FakeSyncSidecar, socket_path: Path) -> None:
    """Paused for a lock: live sessions close, and a new hello gets ``locked``."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        live = await sidecar.phone(PHONE)
        await live.hello()

        acceptor.pause()
        assert await live.recv() is None
        await _until(lambda: acceptor.live_sessions == 0, "the live session to close")

        refused = await sidecar.phone(PHONE)
        await refused.send({"type": "hello", "protocol_version": 1, "cursor": 0})
        error = await refused.recv()
        assert error == {"type": "error", "code": "internal", "message": "locked"}
        assert await refused.recv() is None
        assert acceptor.hub.sessions == ()

        acceptor.resume()
        served = await sidecar.phone(PHONE)
        assert (await served.hello())["type"] == "hello_ack"
    finally:
        await acceptor.aclose()


async def test_panic_lock_pauses_the_acceptor(sidecar: FakeSyncSidecar, socket_path: Path) -> None:
    """The registered panic closer, run off the loop as panic.lock does, closes sessions."""
    acceptor = _acceptor(socket_path)
    panic.register_closer(acceptor.pause)
    await acceptor.start()
    try:
        live = await sidecar.phone(PHONE)
        await live.hello()

        await asyncio.to_thread(panic.lock)
        assert await live.recv() is None

        refused = await sidecar.phone(PHONE)
        await refused.send({"type": "hello", "protocol_version": 1, "cursor": 0})
        assert (await refused.recv()) == {"type": "error", "code": "internal", "message": "locked"}
    finally:
        await acceptor.aclose()


async def test_shutdown_closes_sessions(sidecar: FakeSyncSidecar, socket_path: Path) -> None:
    """``aclose`` ends every session and the pending attach, and releases the sidecar."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    phone = await sidecar.phone(PHONE)
    await phone.hello()
    await _until(lambda: len(sidecar.attach_params) >= 2, "the next attach")

    await acceptor.aclose()

    assert await phone.recv() is None
    assert acceptor.live_sessions == 0
    assert acceptor.hub.sessions == ()
    # The pending attach's socket was released, so no orphan waits in the sidecar.
    await _until(lambda: sidecar.hangups == 1, "the pending attach to hang up")


async def test_startup_backfills_then_reconciles(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup publishes rows the log lacks, then rewrites rows from the log, then serves."""
    from orchestrator import sync_acceptor as module

    chat = InMemoryChatStore()
    log = InMemorySyncStore()
    # A row written outside the log (no record yet): the backfill must publish it.
    chat.set_tool_policy("web_search", "global", None, True, None, updated_at=1_790_000_000.0)
    # A record the log accepted whose projection never ran (a crash between them):
    # the reconcile must write its row.
    log.apply_change(_toggle("global", "set_timer", updated_by=MAC))

    calls: list[tuple[str, str]] = []
    real_backfill, real_reconcile = module.backfill_tool_policy, module.reconcile_tool_policy

    async def backfill(*args: Any, mac_device_id: str) -> int:
        calls.append(("backfill", mac_device_id))
        return await real_backfill(*args, mac_device_id=mac_device_id)

    def reconcile(*args: Any, mac_device_id: str) -> int:
        calls.append(("reconcile", mac_device_id))
        return real_reconcile(*args, mac_device_id=mac_device_id)

    monkeypatch.setattr(module, "backfill_tool_policy", backfill)
    monkeypatch.setattr(module, "reconcile_tool_policy", reconcile)

    acceptor = _acceptor(socket_path, sync_store=log, chat_store=chat)
    await acceptor.start()
    try:
        # A stream is served only once both passes have run.
        await (await sidecar.phone(PHONE)).hello()
        assert calls == [("backfill", MAC), ("reconcile", MAC)]
        assert log.get(tool_toggle_id("global", "web_search")) is not None
        assert chat.get_tool_policy("set_timer", "global", None) is not None
    finally:
        await acceptor.aclose()


async def test_acceptor_runs_without_tools_enabled(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configured sidecar socket alone starts the acceptor in the lifespan."""
    from orchestrator import main

    monkeypatch.setenv("SOTTO_SIDECAR_SOCKET", str(socket_path))
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "false")
    monkeypatch.setattr(main, "store", InMemoryChatStore())
    monkeypatch.setattr(main, "sync_store", InMemorySyncStore())
    monkeypatch.setattr(main, "sync_hub", SyncHub(main.sync_store))

    assert main._build_tool_dispatcher() is None
    acceptor = main._build_sync_acceptor()
    assert acceptor is not None
    monkeypatch.setattr(main, "sync_acceptor", acceptor)

    async with main.lifespan(main.app):
        phone = await sidecar.phone(PHONE)
        assert (await phone.hello())["device_id"] == MAC
    assert acceptor.live_sessions == 0


def test_no_sidecar_socket_builds_no_acceptor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a sidecar socket there is nothing to attach to."""
    from orchestrator import main

    monkeypatch.delenv("SOTTO_SIDECAR_SOCKET", raising=False)
    assert main._build_sync_acceptor() is None


class _RecordingAcceptor:
    """Stands in for the process acceptor to record what the lock routes ask of it."""

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self.calls: list[str] = []

    def pause(self) -> None:
        """Record a pause."""
        self.calls.append("pause")

    def resume(self) -> None:
        """Record a resume."""
        self.calls.append("resume")


async def test_lock_pauses_and_unlock_resumes_the_process_acceptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``POST /v1/lock`` pauses the acceptor first; ``POST /v1/unlock`` resumes it."""
    import httpx

    from orchestrator import main

    recording = _RecordingAcceptor()
    monkeypatch.setattr(main, "sync_acceptor", recording)
    # The real teardown is only inspected, never registered: a lock here must not
    # dispose the module stores or bump the real sync epoch.
    real_register = panic.register_closer
    registered: list[Any] = []
    monkeypatch.setattr(panic, "register_closer", registered.append)
    monkeypatch.setattr(panic, "register_epoch_bumper", lambda bump: None)
    main._register_panic_teardown()
    assert registered[0] is main._pause_sync_acceptor
    real_register(main._pause_sync_acceptor)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/v1/lock")).status_code == 200
        assert recording.calls == ["pause"]
        assert (await client.post("/v1/unlock", json={})).status_code == 200
    assert recording.calls == ["pause", "resume"]


def _spy_passes(monkeypatch: pytest.MonkeyPatch, *, fail_first_backfill: bool = False) -> list[str]:
    """Record each startup pass; optionally lock and fail the first backfill."""
    from orchestrator import sync_acceptor as module

    calls: list[str] = []
    real_backfill, real_reconcile = module.backfill_tool_policy, module.reconcile_tool_policy

    async def backfill(*args: Any, mac_device_id: str) -> int:
        calls.append("backfill")
        if fail_first_backfill and calls.count("backfill") == 1:
            panic.lock()  # A panic lands mid-pass and closes the engines.
            raise RuntimeError("the engine was disposed")
        return await real_backfill(*args, mac_device_id=mac_device_id)

    def reconcile(*args: Any, mac_device_id: str) -> int:
        calls.append("reconcile")
        return real_reconcile(*args, mac_device_id=mac_device_id)

    monkeypatch.setattr(module, "backfill_tool_policy", backfill)
    monkeypatch.setattr(module, "reconcile_tool_policy", reconcile)
    return calls


async def _assert_refused(sidecar: FakeSyncSidecar) -> None:
    """A phone's hello is answered with ``locked`` and its stream closed."""
    phone = await sidecar.phone(PHONE)
    await phone.send({"type": "hello", "protocol_version": 1, "cursor": 0})
    assert await phone.recv() == {"type": "error", "code": "internal", "message": "locked"}
    assert await phone.recv() is None


async def test_a_sidecar_that_never_answers_hello_is_retried(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """A hello timeout is retried like an absent sidecar, never the end of the acceptor."""
    sidecar.stall_hello = True
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        await asyncio.sleep(0.6)  # Several 0.2 s hello timeouts.
        assert acceptor.mac_device_id is None
        assert acceptor.running

        sidecar.stall_hello = False
        phone = await sidecar.phone(PHONE)
        assert (await phone.hello())["device_id"] == MAC
    finally:
        await acceptor.aclose()


async def test_an_acceptor_that_stops_is_logged(
    socket_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Any exit of the background task other than a cancel is an error, not silence."""

    async def explode(self: SyncAcceptor, client: SidecarClient) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(SyncAcceptor, "_run", explode)
    acceptor = _acceptor(socket_path)
    with caplog.at_level(logging.ERROR, logger="orchestrator.sync_acceptor"):
        await acceptor.start()
        await _until(lambda: not acceptor.running, "the task to end")
        await asyncio.sleep(0.01)
    await acceptor.aclose()
    assert [r for r in caplog.records if "stopped" in r.getMessage() and r.exc_info]


async def _assert_stops_on_a_wrong_stream(
    sidecar: FakeSyncSidecar, socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The acceptor closes a stream on the wrong plane, logs once, and stops attaching."""
    acceptor = _acceptor(socket_path)
    with caplog.at_level(logging.DEBUG, logger="orchestrator.sync_acceptor"):
        await acceptor.start()
        try:
            stolen = await sidecar.phone(PHONE)
            # The stream is closed unserved: no hello_ack, no error frame, just EOF.
            assert await stolen.recv() is None
            await _until(lambda: not acceptor.running, "the attach loop to stop")
            # It never asks the sidecar for another stream, so it cannot take the
            # next tool-control stream away from the control channel.
            await asyncio.sleep(0.3)
            assert len(sidecar.attach_params) == 1
            assert acceptor.live_sessions == 0
        finally:
            await acceptor.aclose()
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert "rebuild and restart it" in errors[0].getMessage()
    assert not [r for r in caplog.records if "serving a session" in r.getMessage()]


async def test_a_sidecar_that_hands_sync_a_control_stream_stops_the_acceptor(
    sidecar: FakeSyncSidecar, socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A sync attach answered with a ``sotto/ctrl/1`` stream is closed, once."""
    sidecar.reply_alpn = "sotto/ctrl/1"
    await _assert_stops_on_a_wrong_stream(sidecar, socket_path, caplog)


async def test_a_sidecar_that_echoes_no_alpn_stops_the_acceptor(
    sidecar: FakeSyncSidecar, socket_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A sidecar that predates the sync ALPN echoes none; it is treated the same way."""
    sidecar.reply_alpn = None
    await _assert_stops_on_a_wrong_stream(sidecar, socket_path, caplog)


async def test_a_lock_during_startup_defers_the_passes_until_unlock(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Passes cut short by a lock run again once unlocked; meanwhile hellos get locked."""
    calls = _spy_passes(monkeypatch, fail_first_backfill=True)
    log = InMemorySyncStore()
    chat = InMemoryChatStore()
    log.apply_change(_toggle("global", "set_timer", updated_by=MAC))
    acceptor = _acceptor(socket_path, sync_store=log, chat_store=chat)
    await acceptor.start()
    try:
        await _assert_refused(sidecar)
        assert calls == ["backfill"]

        panic.unlock()
        acceptor.resume()
        await _until(lambda: "reconcile" in calls, "the deferred passes")
        # The cut-short backfill ran again before any reconcile (resume may add a
        # further idempotent run on top).
        assert calls[:3] == ["backfill", "backfill", "reconcile"]
        assert chat.get_tool_policy("set_timer", "global", None) is not None

        phone = await sidecar.phone(PHONE)
        assert (await phone.hello())["type"] == "hello_ack"
    finally:
        await acceptor.aclose()


async def test_an_encrypted_store_without_a_key_waits_for_it(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With encryption on and no key, nothing is served or passed until the key arrives."""
    calls = _spy_passes(monkeypatch)
    crypto.configure(enabled=True)
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        await _assert_refused(sidecar)
        assert calls == []

        crypto.unlock(crypto.generate_key())
        acceptor.resume()
        await _until(lambda: "reconcile" in calls, "the passes")
        phone = await sidecar.phone(PHONE)
        assert (await phone.hello())["type"] == "hello_ack"
    finally:
        await acceptor.aclose()


async def test_a_lock_before_startup_answers_locked_and_clears_on_unlock(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Locked at start: streams still get the locked error, and service follows the unlock."""
    calls = _spy_passes(monkeypatch)
    panic.lock()
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        await _assert_refused(sidecar)
        assert calls == []

        panic.unlock()  # The passes notice on their own; resume is not required.
        await _until(lambda: "reconcile" in calls, "the passes")
        phone = await sidecar.phone(PHONE)
        assert (await phone.hello())["type"] == "hello_ack"
    finally:
        await acceptor.aclose()


async def test_pause_off_the_loop_returns_after_sessions_end(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """A panic closer returns only once the live sessions are gone."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        phone = await sidecar.phone(PHONE)
        await phone.hello()
        assert acceptor.live_sessions == 1

        await asyncio.to_thread(acceptor.pause)
        assert acceptor.live_sessions == 0
    finally:
        await acceptor.aclose()


async def test_a_change_applied_while_paused_is_projected_after_resume(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """The hook stands down while locked, and the resume reconcile writes the row."""
    chat = InMemoryChatStore()
    acceptor = _acceptor(socket_path, chat_store=chat)
    await acceptor.start()
    try:
        await (await sidecar.phone(PHONE)).hello()  # Startup is done.
        acceptor.pause()
        await acceptor.hub.publish(_toggle("global", "web_search", updated_by=MAC))
        assert chat.get_tool_policy("web_search", "global", None) is None

        acceptor.resume()
        await _until(
            lambda: chat.get_tool_policy("web_search", "global", None) is not None,
            "the resume reconcile",
        )
    finally:
        await acceptor.aclose()


async def test_shutdown_waits_for_a_running_reconcile(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reconcile on its worker thread finishes before ``aclose`` returns."""
    import threading

    from orchestrator import sync_acceptor as module

    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def reconcile(*args: Any, mac_device_id: str) -> int:
        entered.set()
        release.wait(WAIT_S)
        order.append("reconcile done")
        return 0

    monkeypatch.setattr(module, "reconcile_tool_policy", reconcile)
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    await _until(entered.is_set, "the reconcile to start")

    closing = asyncio.create_task(acceptor.aclose())
    await asyncio.sleep(0.1)
    assert not closing.done()
    release.set()
    await asyncio.wait_for(closing, WAIT_S)
    order.append("closed")
    assert order == ["reconcile done", "closed"]


async def test_a_restarted_acceptor_is_not_left_paused(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """``start`` clears a pause left over from before an ``aclose``."""
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    acceptor.pause()
    await acceptor.aclose()

    await acceptor.start()
    try:
        phone = await sidecar.phone(PHONE)
        assert (await phone.hello())["type"] == "hello_ack"
    finally:
        await acceptor.aclose()


async def test_aclose_leaves_the_hub_to_its_owner(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acceptor does not close a hub it was handed; the lifespan does."""
    acceptor = _acceptor(socket_path)
    closed: list[bool] = []

    async def record() -> None:
        closed.append(True)

    monkeypatch.setattr(acceptor.hub, "aclose", record)
    await acceptor.start()
    await (await sidecar.phone(PHONE)).hello()
    await acceptor.aclose()
    assert closed == []


async def test_wait_for_device_id_returns_the_id_once_the_sidecar_answers(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    acceptor = _acceptor(socket_path)
    assert await acceptor.wait_for_device_id(5.0) is None  # Not started: it cannot learn it.
    await acceptor.start()
    try:
        assert await acceptor.wait_for_device_id(WAIT_S) == MAC
    finally:
        await acceptor.aclose()


async def test_wait_for_device_id_gives_up_after_its_timeout(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """A sidecar that never says hello leaves the id unknown, and the wait is bounded."""
    sidecar.stall_hello = True
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        started = asyncio.get_running_loop().time()
        assert await acceptor.wait_for_device_id(0.2) is None
        assert asyncio.get_running_loop().time() - started < 2.0
    finally:
        await acceptor.aclose()


async def test_pause_off_the_loop_waits_for_a_pass_in_flight(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A panic closer returns only once a running reconcile has stopped writing."""
    import threading

    from orchestrator import sync_acceptor as module

    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def reconcile(*args: Any, mac_device_id: str) -> int:
        entered.set()
        release.wait(WAIT_S)
        order.append("reconcile done")
        return 0

    monkeypatch.setattr(module, "reconcile_tool_policy", reconcile)
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    try:
        await _until(entered.is_set, "the reconcile to start")

        pausing = asyncio.create_task(asyncio.to_thread(acceptor.pause))
        await asyncio.sleep(0.1)
        assert not pausing.done()
        release.set()
        await asyncio.wait_for(pausing, WAIT_S)
        order.append("paused")
        assert order == ["reconcile done", "paused"]
    finally:
        release.set()
        await acceptor.aclose()


async def test_a_failing_pass_logs_its_traceback_once(
    sidecar: FakeSyncSidecar,
    socket_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A persistent failure is one traceback, then a debug line per retry."""
    from orchestrator import sync_acceptor as module

    attempts: list[int] = []

    async def backfill(*args: Any, mac_device_id: str) -> int:
        attempts.append(1)
        raise RuntimeError("the store is broken")

    monkeypatch.setattr(module, "backfill_tool_policy", backfill)
    acceptor = _acceptor(socket_path)
    with caplog.at_level(logging.DEBUG, logger="orchestrator.sync_acceptor"):
        await acceptor.start()
        try:
            await _until(lambda: len(attempts) >= 3, "three attempts")
        finally:
            await acceptor.aclose()

    tracebacks = [r for r in caplog.records if r.exc_info and "tool_policy" in r.getMessage()]
    assert len(tracebacks) == 1
    retries = [r for r in caplog.records if "failed again" in r.getMessage()]
    assert retries and all(r.levelno == logging.DEBUG for r in retries)


async def test_a_device_id_waiter_parked_before_a_restart_wakes_when_it_arrives(
    sidecar: FakeSyncSidecar, socket_path: Path
) -> None:
    """A restart keeps the one event, so a waiter from before it is woken, not timed out."""
    sidecar.stall_hello = True
    acceptor = _acceptor(socket_path)
    await acceptor.start()
    loop = asyncio.get_running_loop()
    started = loop.time()
    waiter = asyncio.create_task(acceptor.wait_for_device_id(4.0))
    await asyncio.sleep(0.05)
    await acceptor.aclose()

    sidecar.stall_hello = False
    await acceptor.start()
    try:
        assert await asyncio.wait_for(waiter, WAIT_S) == MAC
        assert loop.time() - started < 3.0
    finally:
        await acceptor.aclose()


async def test_the_process_hub_projects_mac_writes_through_the_acceptor(
    sidecar: FakeSyncSidecar, socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lifespan's acceptor shares the process hub, whose hook runs the projection."""
    import httpx

    from orchestrator import main

    # The production wiring, read before anything is swapped.
    assert main.sync_hub._on_applied is main._project_published

    monkeypatch.setenv("SOTTO_SIDECAR_SOCKET", str(socket_path))
    chat = InMemoryChatStore()
    log = InMemorySyncStore()
    monkeypatch.setattr(main, "store", chat)
    monkeypatch.setattr(main, "sync_store", log)
    monkeypatch.setattr(main, "sync_hub", SyncHub(log, on_applied=main._project_published))
    acceptor = main._build_sync_acceptor()
    assert acceptor is not None
    assert acceptor.hub is main.sync_hub
    monkeypatch.setattr(main, "sync_acceptor", acceptor)

    async with main.lifespan(main.app):
        assert await acceptor.wait_for_device_id(WAIT_S) == MAC
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.put(
                "/v1/tools/policy", json={"tool_name": "web_search", "enabled": True}
            )
    assert resp.status_code == 200, resp.text
    record = log.get("tool:global:web_search")
    assert record is not None and record.updated_by == MAC
    row = chat.get_tool_policy("web_search", "global", None)
    assert row is not None and row.enabled is True
