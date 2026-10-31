# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Accept each phone's ``sotto/sync/1`` stream from the sidecar and serve it.

The sidecar admits a paired phone's sync stream and parks it until a local
consumer attaches (transport.md 2.6). :class:`SyncAcceptor` is that consumer: it
keeps one ``control.attach {"alpn": "sotto/sync/1"}`` pending at all times, hands
every stream it receives to a fresh :class:`~orchestrator.sync_engine.SyncSession`
as a tracked task, and attaches again. Several phones work at once because every
session shares one :class:`~orchestrator.sync_engine.SyncHub`.

Startup runs in the background so the server answers at once:

1. Learn the Mac's own endpoint id from the sidecar's ``hello``. launchd does not
   order agents, so the sidecar may come up after the orchestrator; the acceptor
   retries any sidecar failure (absent, refusing, or never answering) with a
   capped backoff until it answers.
2. Start the attach loop, and alongside it the two ``tool_policy`` passes
   (:mod:`orchestrator.tool_projection`): backfill the change log from rows it does
   not know yet, then reconcile ``tool_policy`` from the log, holding the hub's
   ordering lock so a concurrent Mac-side publish cannot interleave with it. A
   stream that arrives before the first attempt finishes waits for it, so no
   session is served ahead of the passes.

The sidecar echoes the plane of each stream it hands over. A sidecar that
predates ``sotto/sync/1`` ignores the requested ALPN and hands over the phone's
next tool-control stream instead; the client closes that stream, and the acceptor
logs one error and stops attaching for the rest of the process, so it never keeps
taking control streams away from the tool channel.

"Locked" means a panic lock, or an encrypted store whose key the phone has not
delivered yet (``crypto`` knows that, the panic flag does not). While locked or
paused, the passes wait (polling at a short fixed interval), the projection hook
stands down, and a new stream's ``hello`` is answered with ``error {code:
internal, message: locked}`` and the stream closed, while the attach loop keeps
running so a phone gets that answer rather than waiting in the sidecar's queue.
A pass a lock cut short, or a failed one, is attempted again, and
:meth:`SyncAcceptor.resume` runs both passes again after an unlock, which writes
anything the hook skipped meanwhile.

A panic lock pauses the acceptor (:meth:`SyncAcceptor.pause`, registered as a
panic closer): every live session is cancelled, and when the panic runs it from
its worker thread the call returns only once those sessions have ended and any
``tool_policy`` pass already running has finished.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable

from orchestrator import crypto, panic
from orchestrator.sidecar import SidecarAlpnMismatchError, SidecarClient, SidecarError
from orchestrator.store import ChatStore
from orchestrator.sync import ERROR, SYNC_ALPN, Change, SyncStreamLike
from orchestrator.sync_engine import CLOSE_TIMEOUT_S, SEND_TIMEOUT_S, SyncHub, SyncSession
from orchestrator.sync_store import SyncStore
from orchestrator.tool_projection import (
    backfill_tool_policy,
    project_change,
    reconcile_tool_policy,
)

_logger = logging.getLogger(__name__)

RETRY_INITIAL_S = 0.5
"""The first wait after the sidecar fails to answer; it doubles on each failure."""

RETRY_MAX_S = 30.0
"""The longest wait between two attempts to reach the sidecar, or to rerun a pass."""

LOCK_POLL_S = 0.5
"""How often the deferred passes check whether the lock has lifted."""

HELLO_TIMEOUT_S = 5.0
"""How long a refused stream is given to send its ``hello`` before it is closed."""

PAUSE_WAIT_S = 2.0
"""How long a pause from another thread waits for the live sessions to end."""

LOCKED_MESSAGE = "locked"
"""The ``error`` message a stream gets while the orchestrator is locked."""


def store_locked() -> bool:
    """Whether the canonical stores cannot be served right now.

    True under a panic lock, and also when field encryption is on but the session
    key has not been delivered yet: the panic flag is clear then, but every
    encrypted read and write would fail.

    Returns:
        True while sync must not be served.
    """
    return panic.is_locked() or (crypto.encryption_enabled() and not crypto.is_unlocked())


class SyncAcceptor:
    """Serves every phone sync stream the sidecar admits, for the life of the process.

    Arguments:
        client_factory: Builds the sidecar client; called once per :meth:`start`.
        sync_store: The canonical change log the sessions replicate.
        hub: The fan-out every session registers with; Mac-side writes publish
            through it. The acceptor uses it but does not close it: its owner does.
        chat_store: The canonical chat store holding ``tool_policy``, which the
            projection writes.
        is_locked: Whether the stores cannot be served right now.
        retry_initial: The first backoff after a failed sidecar call, in seconds.
        retry_max: The backoff ceiling, in seconds.
        hello_timeout: How long a refused stream may take to send its ``hello``.
        lock_poll: How often deferred passes check for an unlock, in seconds.
    """

    def __init__(
        self,
        client_factory: Callable[[], SidecarClient],
        sync_store: SyncStore,
        hub: SyncHub,
        chat_store: ChatStore,
        *,
        is_locked: Callable[[], bool] = store_locked,
        retry_initial: float = RETRY_INITIAL_S,
        retry_max: float = RETRY_MAX_S,
        hello_timeout: float = HELLO_TIMEOUT_S,
        lock_poll: float = LOCK_POLL_S,
    ) -> None:
        self._client_factory = client_factory
        self._sync_store = sync_store
        self._hub = hub
        self._chat_store = chat_store
        self._is_locked = is_locked
        self._retry_initial = retry_initial
        self._retry_max = retry_max
        self._hello_timeout = hello_timeout
        self._lock_poll = lock_poll
        self._client: SidecarClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._passes: asyncio.Task[None] | None = None
        self._pass: asyncio.Task[None] | None = None
        self._passes_again = False
        self._device_id_known = asyncio.Event()
        self._ready = asyncio.Event()
        self._sessions: set[asyncio.Task[None]] = set()
        self._refusals: set[asyncio.Task[None]] = set()
        self._paused = False
        self._mac_device_id: str | None = None

    @property
    def hub(self) -> SyncHub:
        """The fan-out every session registers with."""
        return self._hub

    @property
    def mac_device_id(self) -> str | None:
        """The Mac's own endpoint id, once the sidecar has reported it."""
        return self._mac_device_id

    async def wait_for_device_id(self, timeout: float) -> str | None:
        """Return the Mac's own endpoint id, waiting (bounded) for the sidecar to say it.

        A Mac-side ``tool_policy`` write needs the id to stamp its change, and the
        sidecar may come up after the orchestrator.

        Arguments:
            timeout: How long to wait, in seconds, when the id is not known yet.

        Returns:
            The id, or None when it is still unknown after ``timeout`` (or the
            acceptor is not running, so it cannot learn it).
        """
        if self._mac_device_id is not None or not self.running:
            return self._mac_device_id
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._device_id_known.wait(), timeout)
        return self._mac_device_id

    @property
    def running(self) -> bool:
        """Whether the background task (startup, then the attach loop) is alive."""
        return self._task is not None and not self._task.done()

    @property
    def live_sessions(self) -> int:
        """How many attached streams are being served (or waiting to be) right now."""
        return len(self._sessions)

    async def start(self) -> None:
        """Start the background startup and attach loop; returns at once.

        Raises:
            RuntimeError: If the acceptor is already running.
        """
        if self.running:
            raise RuntimeError("the sync acceptor is already running")
        self._loop = asyncio.get_running_loop()
        self._paused = False
        self._passes_again = False
        self._ready = asyncio.Event()
        # ``_device_id_known`` is kept across restarts: the id never changes back to
        # unknown, and a waiter parked before a restart must be woken by this run.
        self._client = self._client_factory()
        self._task = asyncio.create_task(self._run(self._client), name="sync-acceptor")
        self._task.add_done_callback(_log_unexpected_exit)

    async def aclose(self) -> None:
        """Stop attaching and end every session; the hub is left to its owner.

        Cancelling a pending attach closes its socket, so the sidecar never hands
        the next phone stream to a consumer that has left. A pass already on a
        worker thread is waited for, so it never writes after this returns.
        """
        tasks = [*self._sessions, *self._refusals]
        tasks += [task for task in (self._task, self._passes) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = None
        self._passes = None
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def pause(self) -> None:
        """Stop serving for a panic lock: end every live session, refuse new ones.

        Safe to call from any thread. :func:`orchestrator.panic.lock` runs its
        closers on a worker thread; from there this blocks (up to
        :data:`PAUSE_WAIT_S`) until the sessions have ended on the event loop, so
        none serves another request after the lock, and until a ``tool_policy``
        pass already running has finished, so no reconcile writes to a store the
        lock is closing. Called on the loop itself it cannot wait, and only
        cancels the sessions. New streams are refused, and no new pass starts,
        from the moment it is called.
        """
        self._paused = True
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._cancel_sessions()
            return
        if not loop.is_running():
            return
        ended = asyncio.run_coroutine_threadsafe(self._end_sessions(), loop)
        try:
            ended.result(timeout=PAUSE_WAIT_S)
        except TimeoutError:
            _logger.warning(
                "sync: live sessions or a tool policy pass were still ending when the lock went on"
            )

    def resume(self) -> None:
        """Serve new streams again after an unlock, and rerun the ``tool_policy`` passes.

        The passes run again because the projection hook stood down while locked,
        so a change applied meanwhile is in the log but not yet in ``tool_policy``.
        Safe to call from any thread.
        """
        self._paused = False
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._schedule_passes()
        else:
            loop.call_soon_threadsafe(self._schedule_passes)

    async def project(self, change: Change) -> None:
        """Mirror one accepted change onto ``tool_policy`` (the ``on_applied`` hook).

        Stands down before the Mac's device id is known, and while locked or
        paused; the passes that run after both (startup, and :meth:`resume`) write
        what was skipped.

        Arguments:
            change: A change the log accepted as the winner, or a cascade tombstone.
        """
        mac_device_id = self._mac_device_id
        if mac_device_id is None or self._refusing():
            _logger.debug(
                "sync: not projecting %s now; the next tool policy pass writes it", change.id
            )
            return
        await project_change(change, self._chat_store, mac_device_id=mac_device_id)

    def _cancel_sessions(self) -> None:
        """Cancel every live session; each one aborts its own stream on the way out."""
        if self._sessions:
            _logger.info("sync: closing %d live sessions for a lock", len(self._sessions))
        for task in list(self._sessions):
            task.cancel()

    async def _end_sessions(self) -> None:
        """Cancel every live session, then wait for each and for a pass in flight."""
        tasks = list(self._sessions)
        self._cancel_sessions()
        await asyncio.gather(*tasks, return_exceptions=True)
        in_flight = self._pass
        if in_flight is not None:
            # Waited for, not cancelled: a cancel cannot stop a worker thread, and
            # once refusing, the passes loop starts no further pass.
            await asyncio.wait([in_flight])

    def _refusing(self) -> bool:
        """Whether a new stream is refused rather than served."""
        return self._paused or self._is_locked()

    async def _run(self, client: SidecarClient) -> None:
        """Learn the device id, then attach while the ``tool_policy`` passes run."""
        self._mac_device_id = await self._own_device_id(client)
        self._device_id_known.set()
        self._schedule_passes()
        await self._attach_loop(client)

    async def _own_device_id(self, client: SidecarClient) -> str:
        """Ask the sidecar for the Mac's endpoint id until it answers."""
        delay = self._retry_initial
        failures = 0
        while True:
            try:
                mac_device_id = await client.own_device_id()
            except SidecarError as exc:
                failures += 1
                log = _logger.warning if failures == 1 else _logger.debug
                log("sync: the sidecar is not answering yet (%r); retrying", exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            if failures:
                _logger.info("sync: the sidecar answered after %d attempts", failures + 1)
            return mac_device_id

    def _schedule_passes(self) -> None:
        """Run the ``tool_policy`` passes, or once more after the run in progress."""
        mac_device_id = self._mac_device_id
        if mac_device_id is None or self._task is None:
            return  # Not started yet: startup schedules them once the id is known.
        if self._passes is not None and not self._passes.done():
            self._passes_again = True
            return
        self._passes = asyncio.create_task(self._passes_loop(mac_device_id), name="sync-passes")
        self._passes.add_done_callback(_log_unexpected_exit)

    async def _passes_loop(self, mac_device_id: str) -> None:
        """Run both passes until they complete once, then again if asked meanwhile."""
        delay = self._retry_initial
        failures = 0
        while True:
            while self._refusing():
                await asyncio.sleep(self._lock_poll)
            try:
                await self._run_tracked_pass(mac_device_id)
            except Exception as exc:
                if self._refusing():
                    # A lock landed mid-pass and closed the stores under it; the
                    # passes run again once it lifts.
                    _logger.info("sync: a lock interrupted the tool policy passes; deferring")
                    continue
                failures += 1
                if failures == 1:
                    _logger.exception(
                        "sync: bringing tool_policy in step with the change log failed"
                    )
                else:
                    _logger.debug("sync: the tool policy passes failed again (%r); retrying", exc)
                # Serve anyway: the log is authoritative and the hook projects new
                # changes. Retry the passes in the background.
                self._ready.set()
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            if failures:
                _logger.info(
                    "sync: the tool policy passes succeeded after %d attempts", failures + 1
                )
                failures = 0
            self._ready.set()
            if not self._passes_again:
                return
            self._passes_again = False
            delay = self._retry_initial

    async def _run_tracked_pass(self, mac_device_id: str) -> None:
        """Run both passes once as a task :meth:`pause` can wait for."""
        task = asyncio.create_task(self._run_passes(mac_device_id), name="sync-pass")
        self._pass = task
        try:
            await task
        finally:
            if self._pass is task:
                self._pass = None

    async def _run_passes(self, mac_device_id: str) -> None:
        """Backfill the log from ``tool_policy``, then reconcile ``tool_policy`` from it."""
        published = await backfill_tool_policy(
            self._hub, self._chat_store, mac_device_id=mac_device_id
        )
        # Under the ordering lock: reconcile writes rows from the log, and a
        # Mac-side publish landing between its read and its write could otherwise
        # be overwritten with the older record.
        async with self._hub.ordering():
            written = await _finish_before_cancel(
                asyncio.to_thread(
                    reconcile_tool_policy,
                    self._sync_store,
                    self._chat_store,
                    mac_device_id=mac_device_id,
                )
            )
        if published or written:
            _logger.info(
                "sync: tool policy backfill published %d records; reconcile wrote %d rows",
                published,
                written,
            )

    async def _attach_loop(self, client: SidecarClient) -> None:
        """Keep one attach pending, serving every stream it yields.

        Stops for the rest of the process when the sidecar answers with a stream
        on another plane (or echoes no ALPN): that sidecar predates
        ``sotto/sync/1`` and hands every attach the phone's next tool-control
        stream, so attaching again would keep taking those away from the control
        channel. The client has already closed the one it handed over.
        """
        delay = self._retry_initial
        failures = 0
        while True:
            try:
                stream = await client.attach_stream(SYNC_ALPN)
            except SidecarAlpnMismatchError as exc:
                _logger.error(
                    "sync: %s; the sidecar predates sotto/sync/1, so rebuild and restart it. "
                    "Phone sync stays off until the orchestrator restarts.",
                    exc,
                )
                return
            except SidecarError as exc:
                failures += 1
                log = _logger.warning if failures == 1 else _logger.debug
                log("sync: attaching to the sidecar failed (%r); retrying", exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            except Exception:
                failures += 1
                _logger.exception("sync: attaching to the sidecar failed unexpectedly")
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            if failures:
                _logger.info("sync: attached to the sidecar again")
            failures = 0
            delay = self._retry_initial
            self._accept(stream)

    def _accept(self, stream: SyncStreamLike) -> None:
        """Serve one attached stream as a tracked task, or refuse it while locked."""
        if self._refusing():
            self._start_refusal(stream)
            return
        task = asyncio.create_task(self._serve(stream), name="sync-session")
        self._sessions.add(task)
        task.add_done_callback(self._sessions.discard)

    def _start_refusal(self, stream: SyncStreamLike) -> None:
        """Answer a stream with ``locked`` in a tracked task."""
        task = asyncio.create_task(self._refuse(stream), name="sync-refusal")
        self._refusals.add(task)
        task.add_done_callback(self._refusals.discard)

    async def _serve(self, stream: SyncStreamLike) -> None:
        """Run one session to its end, after the first passes; log a fault, never lose it."""
        peer = stream.peer_device_id
        try:
            await self._ready.wait()
        except asyncio.CancelledError:
            stream.abort()
            raise
        mac_device_id = self._mac_device_id
        if self._refusing() or mac_device_id is None:
            # Locked while it waited for the passes: answer it like any other.
            self._start_refusal(stream)
            return
        session = SyncSession(
            self._sync_store, device_id=mac_device_id, hub=self._hub, on_applied=self.project
        )
        _logger.info("sync: serving a session for %s", peer)
        try:
            await session.serve(stream)
        except asyncio.CancelledError:
            _logger.info("sync: the session for %s was closed", peer)
            raise
        except Exception:
            _logger.exception("sync: the session for %s failed", peer)
            stream.abort()
        else:
            _logger.info("sync: the session for %s ended", peer)

    async def _refuse(self, stream: SyncStreamLike) -> None:
        """Answer a stream's ``hello`` with ``locked`` and close it."""
        _logger.info("sync: refusing a session for %s while locked", stream.peer_device_id)
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stream.recv_frame(), self._hello_timeout)
            message = {"type": ERROR, "code": "internal", "message": LOCKED_MESSAGE}
            await asyncio.wait_for(
                stream.send_frame(json.dumps(message).encode("utf-8")), SEND_TIMEOUT_S
            )
        except (OSError, EOFError, ValueError, TimeoutError) as exc:
            # The stream is already gone or garbled; closing it is all that is left.
            _logger.debug("sync: a refused stream ended early: %r", exc)
        except asyncio.CancelledError:
            stream.abort()
            raise
        try:
            await asyncio.wait_for(stream.aclose(), CLOSE_TIMEOUT_S)
        except (TimeoutError, OSError):
            stream.abort()


async def _finish_before_cancel[T](work: Awaitable[T]) -> T:
    """Await work that cannot be interrupted (a worker thread), even when cancelled.

    A cancel waits for the work to finish and is then re-raised, so the caller
    never returns (or releases a lock) while the work is still writing.
    """
    future = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        await asyncio.gather(future, return_exceptions=True)
        raise


def _log_unexpected_exit(task: asyncio.Task[None]) -> None:
    """Log a background task that ended any way but a cancel: sync is down."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        _logger.error(
            "sync: the acceptor's %s task stopped; phone sync is down until a restart",
            task.get_name(),
            exc_info=exc,
        )
