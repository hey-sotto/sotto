# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Accept each phone's ``sotto/sync/1`` stream from the sidecar and serve it.

The sidecar admits a paired phone's sync stream and parks it until a local
consumer attaches (transport.md 2.6). :class:`SyncAcceptor` is that consumer: it
keeps one ``control.attach {"alpn": "sotto/sync/1"}`` pending at all times, hands
every stream it receives to a fresh :class:`~orchestrator.sync_engine.SyncSession`
as a tracked task, and attaches again. Several phones work at once because every
session shares one :class:`~orchestrator.sync_engine.SyncHub`.

Startup runs in a fixed order, all in the background so the server answers at
once:

1. Learn the Mac's own endpoint id from the sidecar's ``hello``. launchd does not
   order agents, so the sidecar may come up after the orchestrator; the acceptor
   retries with a capped backoff until it answers.
2. Backfill the change log from ``tool_policy`` rows it does not know yet, then
   reconcile ``tool_policy`` from the log (:mod:`orchestrator.tool_projection`).
   Both finish before any stream is served, and the reconcile holds the hub's
   ordering lock so a concurrent Mac-side publish cannot interleave with it.
3. Attach, serve, attach again. A sidecar that goes away fails the pending attach;
   the loop backs off and attaches again once it is back.

The projection hook (:meth:`SyncAcceptor.project`) needs the Mac's device id to
tell a phone's record from the Mac's, so a change applied before that id is known
is not projected; the startup reconcile, which runs after the id is known, writes
it instead.

A panic lock pauses the acceptor (:meth:`SyncAcceptor.pause`, registered as a
panic closer): every live session is cancelled, and while paused or locked a new
stream's ``hello`` is answered with ``error {code: internal, message: locked}``
and the stream closed. :meth:`SyncAcceptor.resume` lifts the pause after an
unlock.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable

from orchestrator import panic
from orchestrator.sidecar import (
    SidecarClient,
    SidecarProtocolError,
    SidecarRPCError,
    SidecarUnavailableError,
)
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
"""The longest wait between two attempts to reach the sidecar."""

HELLO_TIMEOUT_S = 5.0
"""How long a refused stream is given to send its ``hello`` before it is closed."""

LOCKED_MESSAGE = "locked"
"""The ``error`` message a stream gets while the orchestrator is locked."""

_SIDECAR_ERRORS = (SidecarUnavailableError, SidecarProtocolError, SidecarRPCError)


class SyncAcceptor:
    """Serves every phone sync stream the sidecar admits, for the life of the process.

    Arguments:
        client_factory: Builds the sidecar client; called once per :meth:`start`.
        sync_store: The canonical change log the sessions replicate.
        hub: The fan-out every session registers with; Mac-side writes publish
            through it.
        chat_store: The canonical chat store holding ``tool_policy``, which the
            projection writes.
        is_locked: Whether the orchestrator is panic-locked right now.
        retry_initial: The first backoff after a failed sidecar call, in seconds.
        retry_max: The backoff ceiling, in seconds.
        hello_timeout: How long a refused stream may take to send its ``hello``.
    """

    def __init__(
        self,
        client_factory: Callable[[], SidecarClient],
        sync_store: SyncStore,
        hub: SyncHub,
        chat_store: ChatStore,
        *,
        is_locked: Callable[[], bool] = panic.is_locked,
        retry_initial: float = RETRY_INITIAL_S,
        retry_max: float = RETRY_MAX_S,
        hello_timeout: float = HELLO_TIMEOUT_S,
    ) -> None:
        self._client_factory = client_factory
        self._sync_store = sync_store
        self._hub = hub
        self._chat_store = chat_store
        self._is_locked = is_locked
        self._retry_initial = retry_initial
        self._retry_max = retry_max
        self._hello_timeout = hello_timeout
        self._client: SidecarClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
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

    @property
    def live_sessions(self) -> int:
        """How many attached streams are being served right now."""
        return len(self._sessions)

    async def start(self) -> None:
        """Start the background startup and attach loop; returns at once.

        Raises:
            RuntimeError: If the acceptor is already running.
        """
        if self._task is not None and not self._task.done():
            raise RuntimeError("the sync acceptor is already running")
        self._loop = asyncio.get_running_loop()
        self._client = self._client_factory()
        self._task = asyncio.create_task(self._run(self._client), name="sync-acceptor")

    async def aclose(self) -> None:
        """Stop attaching, end every session, and wait for in-flight writes.

        Cancelling a pending attach closes its socket, so the sidecar never hands
        the next phone stream to a consumer that has left.
        """
        tasks = [*self._sessions, *self._refusals]
        if self._task is not None:
            tasks.append(self._task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = None
        # A push or publish already committed runs to completion detached; wait
        # for it so its projection and fan-out are not cut off mid-write.
        await self._hub.aclose()
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def pause(self) -> None:
        """Stop serving for a panic lock: close every live session, refuse new ones.

        Safe to call from any thread: :func:`orchestrator.panic.lock` runs its
        closers on a worker thread, so the sessions are cancelled on the event loop
        that owns them. New streams are refused from the moment this returns.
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
        else:
            loop.call_soon_threadsafe(self._cancel_sessions)

    def resume(self) -> None:
        """Serve new streams again after an unlock."""
        self._paused = False

    async def project(self, change: Change) -> None:
        """Mirror one accepted change onto ``tool_policy`` (the ``on_applied`` hook).

        A change applied before the Mac's device id is known is left to the
        startup reconcile, which runs once the id is known.

        Arguments:
            change: A change the log accepted as the winner, or a cascade tombstone.
        """
        mac_device_id = self._mac_device_id
        if mac_device_id is None:
            _logger.debug(
                "sync: %s applied before the Mac's device id is known; the startup "
                "reconcile projects it",
                change.id,
            )
            return
        await project_change(change, self._chat_store, mac_device_id=mac_device_id)

    def _cancel_sessions(self) -> None:
        """Cancel every live session; each one aborts its own stream on the way out."""
        if self._sessions:
            _logger.info("sync: closing %d live sessions for a lock", len(self._sessions))
        for task in list(self._sessions):
            task.cancel()

    def _refusing(self) -> bool:
        """Whether a new stream is refused rather than served."""
        return self._paused or self._is_locked()

    async def _run(self, client: SidecarClient) -> None:
        """Learn the device id, bring ``tool_policy`` in step, then accept streams."""
        mac_device_id = await self._own_device_id(client)
        self._mac_device_id = mac_device_id
        await self._sync_tool_policy(mac_device_id)
        await self._attach_loop(client)

    async def _own_device_id(self, client: SidecarClient) -> str:
        """Ask the sidecar for the Mac's endpoint id until it answers."""
        delay = self._retry_initial
        failures = 0
        while True:
            try:
                mac_device_id = await client.own_device_id()
            except _SIDECAR_ERRORS as exc:
                failures += 1
                log = _logger.warning if failures == 1 else _logger.debug
                log("sync: the sidecar is not answering yet (%r); retrying", exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            if failures:
                _logger.info("sync: the sidecar answered after %d attempts", failures + 1)
            return mac_device_id

    async def _sync_tool_policy(self, mac_device_id: str) -> None:
        """Backfill the log from ``tool_policy``, then reconcile ``tool_policy`` from it.

        Both need the store, so they wait out a lock first. A failure is logged and
        does not stop the acceptor: the log stays authoritative, and the next start
        runs both passes again.
        """
        delay = self._retry_initial
        while self._is_locked():
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._retry_max)
        try:
            published = await backfill_tool_policy(
                self._hub, self._chat_store, mac_device_id=mac_device_id
            )
            # Under the ordering lock: reconcile writes rows from the log, and a
            # Mac-side publish landing between its read and its write could
            # otherwise be overwritten with the older record.
            async with self._hub.ordering():
                written = await asyncio.to_thread(
                    reconcile_tool_policy,
                    self._sync_store,
                    self._chat_store,
                    mac_device_id=mac_device_id,
                )
        except Exception:
            _logger.exception("sync: bringing tool_policy in step with the change log failed")
            return
        if published or written:
            _logger.info(
                "sync: tool policy backfill published %d records; reconcile wrote %d rows",
                published,
                written,
            )

    async def _attach_loop(self, client: SidecarClient) -> None:
        """Keep one attach pending, serving every stream it yields."""
        delay = self._retry_initial
        failures = 0
        while True:
            try:
                stream = await client.attach_stream(SYNC_ALPN)
            except _SIDECAR_ERRORS as exc:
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
            task = asyncio.create_task(self._refuse(stream), name="sync-refusal")
            self._refusals.add(task)
            task.add_done_callback(self._refusals.discard)
            return
        mac_device_id = self._mac_device_id
        assert mac_device_id is not None, "streams are attached only after startup"
        session = SyncSession(
            self._sync_store, device_id=mac_device_id, hub=self._hub, on_applied=self.project
        )
        task = asyncio.create_task(self._serve(session, stream), name="sync-session")
        self._sessions.add(task)
        task.add_done_callback(self._sessions.discard)

    async def _serve(self, session: SyncSession, stream: SyncStreamLike) -> None:
        """Run one session to its end, logging a fault instead of losing it."""
        peer = stream.peer_device_id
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
