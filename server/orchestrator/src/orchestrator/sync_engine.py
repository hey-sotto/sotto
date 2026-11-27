# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The Mac-side sync peer: one session per phone over ``sotto/sync/1``.

:class:`SyncSession` is the canonical half of ``docs/specs/sync.md`` sections 5,
6, and 10. It serves one attached peer stream: it answers ``hello`` with the
store's epoch and head (deciding whether the phone must full-resync), serves
``pull`` from the change log, applies ``push`` under last-write-wins and answers
per change, replies to ``ping``, and streams live ``batch`` messages while the
session stays open.

:class:`SyncHub` is the fan-out: the Mac's own writes (the agent loop, the
mac-app, the REST surface) go through :meth:`SyncHub.publish`, which applies them
to the canonical store and pushes the resulting change to every open session. A
change a phone pushed is broadcast to the *other* sessions, never echoed back to
its author, which the author would only re-apply as a no-op.

Authorization is the peer identity and nothing else: the sidecar hands the session
an already-verified ``peer_device_id`` for a peer that cleared the NodeId
allowlist, so there is no per-message auth on this plane (sync.md section 2). The
one thing a session does check is that a pushed change is *stamped* with that
verified identity: ``updated_by`` is the LWW tiebreak, so a peer that could claim
another device's id could win every tie as that device. A mismatch is rejected
(``updated_by_mismatch``) and never reaches the log.

Every store call runs on a worker thread (:func:`asyncio.to_thread`): the SQL
backend retries a locked database with a blocking sleep, which would otherwise
stall every other session on the loop.

The session is transport-agnostic by design: it talks to a
:class:`~orchestrator.sync.SyncStreamLike`, so the same engine serves an attached
iroh stream in production and an in-memory duplex in tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

from orchestrator import sync
from orchestrator.sync import (
    BATCH,
    ERROR,
    HELLO,
    HELLO_ACK,
    MAX_SYNC_FRAME,
    PONG,
    PUSH_ACK,
    SYNC_PROTOCOL_VERSION,
    Change,
    ChangeError,
    ErrorCode,
    FrameTooLargeError,
    SyncStreamLike,
)
from orchestrator.sync_store import DEFAULT_PULL_LIMIT, ApplyResult, SyncStore

_logger = logging.getLogger(__name__)

type AppliedHook = Callable[[Change], Awaitable[None]]
"""Called once per change the log accepted as the winner (pushed or cascaded)."""

UPDATED_BY_MISMATCH = "updated_by_mismatch"
"""The ``push_ack`` reject reason for a change not stamped with the peer's id."""

TOO_LARGE = "too_large"
"""The ``push_ack`` reject reason for a change no ``batch`` frame could carry."""

MAX_PUSH_CHANGES = 1000
"""The most changes one ``push`` may carry (sync.md 5.5); a larger one is refused.

The whole push is applied under the hub's ordering lock, so an unbounded one would
hold every other writer. It matches the pull page ceiling.
"""

SEND_TIMEOUT_S = 5.0
"""How long one queued write may take before the peer is judged stalled and dropped."""

QUEUE_LIMIT = 64
"""How many unsent server-initiated messages a session may hold before it is dropped."""

CLOSE_TIMEOUT_S = 1.0
"""How long a graceful close may take before the stream is aborted instead."""

BATCH_BYTE_BUDGET = MAX_SYNC_FRAME - 4096
"""The most change bytes one ``batch`` frame carries, leaving room for its envelope."""

HELLO_READ_ATTEMPTS = 3
"""How many times a ``hello`` re-reads the log while live changes land inside the read."""

MAX_RESULT_ID = 128
"""The most characters of a pushed change's id a ``push_ack`` result echoes.

Every legitimate id is far shorter (a UUID, or a ``tool:`` id); the cap keeps a
push of junk ids from inflating its ack past the frame ceiling.
"""

MAX_RESULT_REASON = 256
"""The most characters of a ``rejected`` result's reason (which may quote the value)."""

_MAX_SEQ = 2**63 - 1
"""The widest seq the log can assign, used to size a change before it has one."""


class ProtocolError(Exception):
    """The peer broke the sync protocol; the session ends on ``bad_request``.

    Deliberately not a :class:`ValueError`: a ``ValueError`` raised anywhere else
    (a store bug, say) is an internal fault, logged with its traceback, never
    blamed on the peer.
    """


class PushTooLargeError(ProtocolError):
    """A ``push`` carried more than :data:`MAX_PUSH_CHANGES` changes."""


class ChangeTooLargeError(ValueError):
    """A change is too large for any ``batch`` frame, so it could never be replicated."""


class SyncSession:
    """One phone's sync session over an attached ``sotto/sync/1`` stream.

    A session is single-use: it serves exactly one stream, and :meth:`serve`
    refuses a second call, since its queue, drain state and failure flag belong to
    that stream. Construct a new session for every attached stream.
    """

    def __init__(
        self,
        store: SyncStore,
        *,
        device_id: str,
        hub: SyncHub | None = None,
        on_applied: AppliedHook | None = None,
        send_timeout: float = SEND_TIMEOUT_S,
        queue_limit: int = QUEUE_LIMIT,
    ) -> None:
        """Bind a session to the canonical store.

        Arguments:
            store: The canonical change log this session replicates.
            device_id: The Mac's own ``device_id`` (its endpoint id), reported in
                ``hello_ack`` and stamped on Mac-side writes.
            hub: The fan-out registry for live updates, or None for a session that
                serves pulls and pushes but streams no server-initiated batches.
            on_applied: Awaited once for each pushed change the log accepted as
                the winner (sequenced) and for each cascade tombstone it
                triggered. Stale and rejected changes never reach it. A hook that
                raises is logged and does not end the session.
            send_timeout: Seconds one queued write may take before the peer is
                treated as stalled and the session is dropped.
            queue_limit: Messages (replies, push acks and live batches) a session
                may hold unsent before it is dropped as too slow.
        """
        self._store = store
        self._device_id = device_id
        self._hub = hub
        self._on_applied = on_applied
        self._stream: SyncStreamLike | None = None
        self._served = False
        self._write_lock = asyncio.Lock()
        # Everything the Mac sends but a final error (hello_ack, pull replies, pong,
        # push acks, live batches) goes through one bounded queue drained by a
        # writer task, so nothing ever awaits a peer's flow control unbounded, a
        # stalled peer is caught by the writer's send timeout however idle the
        # session is, and enqueue order is the wire order. A reply carries a future
        # the writer resolves once it is written (or abandoned), which the reader
        # awaits before taking the next request.
        self._outbox: asyncio.Queue[tuple[dict[str, Any], asyncio.Future[None] | None]] = (
            asyncio.Queue(maxsize=queue_limit)
        )
        self._send_timeout = send_timeout
        self._writer: asyncio.Task[None] | None = None
        # Set once the session is ending on an error frame: nothing may be queued
        # behind it, so the error is the last frame the peer sees.
        self._failed = False
        self._pushes: set[asyncio.Future[None]] = set()
        # Live streaming starts only after the phone has drained its pulls
        # (section 6.3); until then a live batch would carry a next_cursor above
        # changes it has not pulled, and the phone would skip them.
        self._caught_up = False
        # Set when a live batch was skipped because the phone was not caught up. A
        # pull reads the log on a worker thread, so a change can be accepted (and
        # skipped here) after that read but before the pull arms live streaming;
        # the pull checks this flag so it never reports "at head" over such a change.
        self._live_skipped = False

    @property
    def device_id(self) -> str:
        """The Mac's own device id, as reported to the peer."""
        return self._device_id

    async def serve(self, stream: SyncStreamLike) -> None:
        """Serve one peer stream until it closes or the protocol is violated.

        The phone drives the session (section 5): the first frame must be
        ``hello``, and anything else is a ``bad_request`` that ends the stream. A
        protocol error is always reported with an ``error`` message before the
        close, so the peer learns why rather than seeing a bare reset.

        Arguments:
            stream: The attached, peer-verified sync stream.

        Raises:
            RuntimeError: If this session has already served a stream.
        """
        if self._served:
            raise RuntimeError("a SyncSession serves one stream; construct one per stream")
        self._served = True
        self._stream = stream
        self._writer = asyncio.create_task(self._write_outbox())
        flush = True
        cancelled = False
        try:
            if not await self._handshake(stream):
                return
            await self._run(stream)
        except asyncio.CancelledError:
            cancelled = True
            flush = False
            raise
        except Exception as exc:
            flush = False
            if self._stream is None:
                # Dropped: `_drop` aborted the transport, so the read that was
                # pending fails (a reset, an incomplete read). That is the end the
                # drop already logged, not a fault, and nothing can reach the peer.
                if isinstance(exc, OSError | EOFError):
                    _logger.debug("dropped sync session ended: %r", exc)
                else:
                    _logger.error("sync session failed after it was dropped", exc_info=exc)
            elif isinstance(exc, ConnectionError | asyncio.IncompleteReadError):
                # The peer's stream broke (a reset, or the sidecar closing it inside
                # a frame): the phone went away, which is not a fault of ours, and
                # an error frame could not reach it anyway.
                self._drop(f"the stream broke: {exc!r}")
            else:
                code, detail = _error_for(exc)
                await self._fail(stream, code, detail)
        finally:
            if self._hub is not None:
                self._hub.unregister(self)
            await self._stop_writer(flush=flush and self._stream is not None)
            dropped = self._stream is None
            self._stream = None
            if cancelled or dropped:
                # Torn down, or given up on as stalled: a graceful close would wait
                # on the peer's receive window, so abort.
                stream.abort()
            else:
                await _close(stream)

    async def _fail(self, stream: SyncStreamLike, code: ErrorCode, detail: str) -> None:
        """End the session on an error frame that is the last frame the peer receives.

        Registration is dropped and the queue sealed first, so no live batch can
        follow it; what is already queued is sent before it.
        """
        self._failed = True
        self._caught_up = False
        if self._hub is not None:
            self._hub.unregister(self)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._outbox.join(), self._send_timeout)
        await self._send_error(stream, code, detail)

    async def _stop_writer(self, *, flush: bool) -> None:
        """End the writer task, first letting it send what is already queued."""
        writer, self._writer = self._writer, None
        if writer is None:
            return
        try:
            if flush:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._outbox.join(), self._send_timeout)
        finally:
            # Even if this wait is itself cancelled, the writer must not outlive it.
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)

    async def _write_outbox(self) -> None:
        """Send queued messages in order; a stalled or broken peer drops the session."""
        while True:
            message, written = await self._outbox.get()
            try:
                stream = self._stream
                if stream is not None:
                    await asyncio.wait_for(self._send(stream, message), self._send_timeout)
            except (OSError, RuntimeError, TimeoutError) as exc:
                # A lost message is not recoverable by the next one: the log is
                # compacted, so its row now sits below any later cursor. End the
                # session; the phone reconnects and re-drains from its cursor.
                self._drop(f"a write failed: {exc!r}")
            except Exception:
                _logger.exception("sync writer failed")
                self._drop("the writer failed")
            finally:
                _settle(written)
                self._outbox.task_done()

    def _drop(self, reason: str) -> None:
        """End live delivery and close the stream, without waiting on the peer."""
        stream, self._stream = self._stream, None
        self._caught_up = False
        while not self._outbox.empty():
            _, written = self._outbox.get_nowait()
            _settle(written)
            self._outbox.task_done()
        if stream is None:
            return
        _logger.info("dropping sync session: %s", reason)
        # Abortive, not graceful: the write buffer is non-empty on a stall, so a
        # graceful close would never complete and the reader would stay parked.
        stream.abort()

    def enqueue(
        self, message: dict[str, Any], *, written: asyncio.Future[None] | None = None
    ) -> bool:
        """Queue one outbound message; drop the session if it is too far behind.

        Never waits on the peer. Returns whether the message was queued.

        Arguments:
            message: The message to send.
            written: Resolved once the writer has sent the message, or given up on
                it (a failed write, or the session dropped), if the message was
                queued.
        """
        if self._stream is None or self._failed:
            return False
        try:
            self._outbox.put_nowait((message, written))
        except asyncio.QueueFull:
            self._drop("the peer is too slow: its send queue is full")
            return False
        return True

    async def _reply(self, message: dict[str, Any]) -> None:
        """Queue a reply and wait until the writer has sent it or given up on it.

        Holding the next request until then keeps request-reply backpressure: a
        peer that pipelines pulls without reading cannot pile pages up in the
        queue. The reply waits behind everything already queued, and the send
        timeout bounds each write, not the queue: a phone that reads just fast
        enough never to time out can hold its own reply (and so its own session's
        next request) for up to ``queue_limit`` times ``send_timeout``. Only that
        session waits; a write that does time out drops it, which settles the reply.
        """
        written: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        if self.enqueue(message, written=written):
            await written

    async def send_live(self, changes: list[Change]) -> None:
        """Push a server-initiated batch to this session (section 6.3).

        Silently skipped while the phone is still draining its initial pulls: a
        live batch carries a ``next_cursor``, and the phone advances its cursor to
        it, so streaming ahead of the drain would strand every change in between.
        The drain the phone is already running picks the change up instead.

        Only queues the batch (see :meth:`enqueue`): the writer task does the
        network write, so a stalled peer never holds the caller. A peer that
        cannot keep up is dropped; the phone reconnects and pulls from its durable
        cursor, so a lost live batch costs a round trip, never data.

        Arguments:
            changes: The already-applied, already-sequenced changes to stream.
        """
        await self.send_chunks(_chunk_by_bytes(changes))

    async def send_chunks(self, chunks: list[list[Change]]) -> None:
        """Queue live batches already split to fit a frame (see :meth:`send_live`).

        The hub chunks a fan-out once and hands every session the same runs, so a
        change is measured once per fan-out rather than once per session.

        Arguments:
            chunks: Runs of applied, sequenced changes, each fitting one frame.
        """
        if self._stream is None or not chunks:
            return
        if not self._caught_up:
            self._live_skipped = True
            return
        for chunk in chunks:
            if not self.enqueue(_batch(chunk, next_cursor=chunk[-1].seq or 0, has_more=False)):
                return

    async def _handshake(self, stream: SyncStreamLike) -> bool:
        """Run the ``hello`` exchange; return whether the session may continue."""
        message = await self._recv(stream)
        if message is None:
            return False
        if message.get("type") != HELLO:
            await self._send_error(stream, "bad_request", "the first message must be hello")
            return False

        version = message.get("protocol_version", SYNC_PROTOCOL_VERSION)
        if not isinstance(version, int) or version > SYNC_PROTOCOL_VERSION:
            await self._send_error(
                stream,
                "protocol_version",
                f"server requires protocol_version {SYNC_PROTOCOL_VERSION}",
            )
            return False

        # The phone's claimed ``device_id`` is deliberately not read: the peer's
        # real identity is the verified endpoint the sidecar attached, and a
        # claimed one would only be a way to spoof an LWW tiebreak (section 2).
        # Registered before the log is read, not after the ack: the read runs off
        # the loop, so a change accepted meanwhile must find this session to flag
        # (a session the hub cannot see would simply never hear about it).
        if self._hub is not None:
            self._hub.register(self)
        for _ in range(HELLO_READ_ATTEMPTS):
            self._live_skipped = False
            head, epoch, gc_watermark = await asyncio.to_thread(self._log_position)
            if not self._live_skipped:
                break
            # A change landed inside the read and was skipped (this session was
            # not caught up), so `head` may sit below it. Read again rather than
            # report a head the phone would then trust over a change it never got.
            # Bounded: a log that keeps moving leaves `_live_skipped` set, which
            # keeps live streaming off, so the phone drains by pull instead.
        cursor = message.get("cursor") or 0
        cursor = cursor if isinstance(cursor, int) and not isinstance(cursor, bool) else 0
        full_resync = _needs_full_resync(
            peer_epoch=message.get("epoch"),
            epoch=epoch,
            cursor=cursor,
            head=head,
            gc_watermark=gc_watermark,
        )
        # A phone that arrives already at head with nothing to resync has no drain
        # to run, so live streaming may start immediately (section 6.2).
        # No await since the loop above, so nothing can be skipped between the
        # stable read and arming live streaming here.
        self._caught_up = not full_resync and cursor == head and not self._live_skipped
        await self._reply(
            {
                "type": HELLO_ACK,
                "protocol_version": SYNC_PROTOCOL_VERSION,
                "device_id": self._device_id,
                "epoch": epoch,
                "full_resync": full_resync,
                "head": head,
            }
        )
        return True

    def _log_position(self) -> tuple[int, str, int]:
        """Read ``(head, epoch, gc_watermark)`` in one worker-thread hop."""
        return self._store.head(), self._store.epoch(), self._store.gc_watermark()

    def _page(self, since: int, limit: int) -> tuple[list[Change], int, bool]:
        """Read one pull page and whether the log holds more past it.

        ``next_cursor`` is the seq of the last record the page *passed*, sent or
        skipped. A record too large for any frame is logged and skipped (a backstop:
        push and publish refuse such a record, so only a log written some other way
        can hold one), and the cursor moves over it, so a page can come back empty
        with a ``next_cursor`` above ``since``. A page that passed nothing holds the
        client's cursor where it is: the phone stores ``next_cursor`` verbatim, so
        anything else would move it over changes it has not applied (or, from a
        live cursor, rewind it to the start of the log). ``has_more`` asks the log,
        not ``head``: ``head`` is a monotonic counter, and collecting a tombstone
        that held the newest seq leaves it above every surviving row, which would
        tell the phone to pull again forever.
        """
        fetched = self._store.changes_since(since, limit)
        # Held to the frame ceiling by bytes, not only by count: the page stops at
        # the byte budget and `has_more` (asked of the log) sends the phone back.
        changes: list[Change] = []
        used = 0
        next_cursor = since
        for change in fetched:
            size = _wire_size(change)
            if size > BATCH_BYTE_BUDGET:
                _logger.error(
                    "sync change %s %s is %d bytes, over the frame limit; it cannot be sent",
                    change.entity,
                    change.id,
                    size,
                )
                next_cursor = change.seq or next_cursor
                continue
            if changes and used + size > BATCH_BYTE_BUDGET:
                break
            changes.append(change)
            used += size
            next_cursor = change.seq or next_cursor
        return changes, next_cursor, bool(self._store.changes_since(next_cursor, 1))

    async def _run(self, stream: SyncStreamLike) -> None:
        """Dispatch messages until the peer closes the stream."""
        while (payload := await stream.recv_frame()) is not None:
            if self._stream is None:
                # Dropped while handling the previous request: an aborted transport
                # can still yield frames the peer had already sent. Serving them
                # would apply pushes that can never be acknowledged, and decoding
                # them could raise a protocol error on a session that is already
                # over, so the check comes before anything that can raise.
                _logger.debug("dropped sync session: ignoring the frames buffered after it")
                return
            message = _decode(payload)
            match message.get("type"):
                case sync.PULL:
                    await self._handle_pull(message)
                case sync.PUSH:
                    await self._handle_push(stream, message)
                case sync.PING:
                    await self._reply({"type": PONG, "t": message.get("t")})
                case sync.PONG:
                    continue
                case sync.ERROR:
                    _logger.info(
                        "peer ended the sync session: %s", message.get("code", "unspecified")
                    )
                    return
                case unknown:
                    # Additive message types must not tear the link down (13).
                    _logger.debug("ignoring unknown sync message type %r", unknown)

    async def _handle_pull(self, message: dict[str, Any]) -> None:
        """Serve one ``pull`` from the change log (section 5.3, 5.4)."""
        since = message.get("since", 0)
        since = since if isinstance(since, int) and not isinstance(since, bool) else 0
        limit = message.get("limit", DEFAULT_PULL_LIMIT)
        limit = (
            limit if isinstance(limit, int) and not isinstance(limit, bool) else DEFAULT_PULL_LIMIT
        )

        self._live_skipped = False
        changes, next_cursor, has_more = await asyncio.to_thread(self._page, since, limit)
        if not has_more and self._live_skipped:
            # A change was accepted while the read was off the loop and was skipped
            # as "still draining"; it may be above this page. Say there is more so
            # the phone pulls again and finds it, instead of arming live streaming
            # over a gap.
            has_more = True
        if not has_more:
            # Armed before the await, not after: a change the Mac accepts while
            # this batch is being written would otherwise be dropped as "still
            # draining" and never pulled, since the phone now believes it is at
            # head. Set here, its live batch queues behind this one and arrives in
            # order.
            self._caught_up = True
        await self._reply(_batch(changes, next_cursor=next_cursor, has_more=has_more))

    async def _handle_push(self, stream: SyncStreamLike, message: dict[str, Any]) -> None:
        """Apply one ``push`` and answer per change (sections 5.5, 5.6, 9.1)."""
        raw_changes = message.get("changes")
        if not isinstance(raw_changes, list):
            # A malformed message, not a malformed change: there is nothing to answer
            # per change, so it ends the session on bad_request like any bad frame.
            raise ProtocolError("push.changes must be an array")

        if len(raw_changes) > MAX_PUSH_CHANGES:
            # The push runs under the hub's ordering lock, so its size is bounded.
            # Reported as a protocol error (the phone must send smaller pushes).
            raise PushTooLargeError(
                f"push carries {len(raw_changes)} changes, over the limit of {MAX_PUSH_CHANGES}"
            )

        # With a hub, the hub's ordering lock is held from the first apply until the
        # batches are queued on every session (never across a network write), so
        # two writers' live batches reach a phone in the order their seqs were
        # assigned.
        # Detached from this task: the apply runs on a worker thread and commits its
        # seq whether or not the session is still here, so the hook and the fan-out
        # must follow even if serve is cancelled mid-push.
        work = asyncio.ensure_future(self._guarded_push(stream, raw_changes))
        if self._hub is not None:
            self._hub.track(work)
        else:
            self._pushes.add(work)
            work.add_done_callback(self._pushes.discard)
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            work.add_done_callback(_log_orphaned)
            raise

    async def _guarded_push(self, stream: SyncStreamLike, raw_changes: list[Any]) -> None:
        """Run one push under the hub's ordering lock, when there is a hub."""
        guard = self._hub.ordering() if self._hub is not None else contextlib.nullcontext()
        async with guard:
            await self._apply_push(stream, raw_changes)

    async def _apply_push(self, stream: SyncStreamLike, raw_changes: list[Any]) -> None:
        """Apply, mirror, acknowledge and fan out one push (caller holds the hub guard)."""
        results: list[dict[str, Any]] = []
        accepted: list[Change] = []
        cascaded: list[Change] = []
        try:
            for raw in raw_changes:
                try:
                    change = Change.from_wire(raw)
                except ChangeError as exc:
                    results.append(
                        {
                            "id": _raw_id(raw),
                            "status": "rejected",
                            "reason": str(exc)[:MAX_RESULT_REASON],
                        }
                    )
                    continue
                if change.updated_by != stream.peer_device_id:
                    # `updated_by` is the LWW tiebreak, so it must be the verified
                    # peer's own id: a claimed one would let this peer win ties as
                    # another device. Refused before the log sees it.
                    _logger.warning(
                        "sync push from %s stamped updated_by %s; rejecting %s %s",
                        stream.peer_device_id,
                        change.updated_by,
                        change.entity,
                        change.id,
                    )
                    results.append(
                        {"id": change.id, "status": "rejected", "reason": UPDATED_BY_MISMATCH}
                    )
                    continue
                if not _fits_a_batch(change):
                    # Accepted, it could never be sent on: every batch would skip it,
                    # and the phones would diverge silently. Refused before the log.
                    _logger.warning(
                        "sync push from %s carries %s %s too large for a batch; rejecting it",
                        stream.peer_device_id,
                        change.entity,
                        change.id,
                    )
                    results.append({"id": change.id, "status": "rejected", "reason": TOO_LARGE})
                    continue
                outcome = await asyncio.to_thread(self._store.apply_change, change)
                results.append(_push_result(change, outcome))
                if outcome.status == "applied":
                    accepted.append(_sequenced(change, outcome.seq))
                    cascaded.extend(outcome.cascade)
        finally:
            # Whatever was applied is mirrored and fanned out even if a later change
            # in the push faulted: the log already holds it, and the other sessions
            # would otherwise never hear of it. In seq order: a cascade tombstone
            # seq-ordered below a later pushed change must reach the hook (and every
            # batch) before it, or a projection would delete a row the log keeps.
            ordered = _by_seq(accepted + cascaded)
            await _notify_applied(self._on_applied, ordered)
            if self._hub is not None and ordered:
                await self._hub.broadcast(ordered, exclude=self)

        # The ack and the pusher's own cascade take the same queue as every other
        # message, after the others' fan-out and in seq order, so a pusher whose link
        # breaks on its ack has already cost nobody a change. The pusher holds its
        # own changes but not the cascade the Mac performed on its behalf, so that
        # comes straight back (section 9.1 and the section 11 transcript) through the
        # same drain gate as any live batch.
        # Exactly one ack per push (section 5.6): stale results carry the Mac's
        # winners, so winners that would outgrow the frame are left out.
        self.enqueue({"type": PUSH_ACK, "results": _ack_results(results)})
        if cascaded:
            await self.send_live(_by_seq(cascaded))

    async def _recv(self, stream: SyncStreamLike) -> dict[str, Any] | None:
        """Read and decode one message, or None at a clean end of stream."""
        payload = await stream.recv_frame()
        if payload is None:
            return None
        return _decode(payload)

    async def _send(self, stream: SyncStreamLike, message: dict[str, Any]) -> None:
        """Serialize and write one message (the writer task's, or a final error's)."""
        payload = json.dumps(message).encode("utf-8")
        async with self._write_lock:
            await stream.send_frame(payload)

    async def _send_error(self, stream: SyncStreamLike, code: ErrorCode, detail: str) -> None:
        """Send one ``error`` message before the stream closes (section 5.8)."""
        try:
            await asyncio.wait_for(
                self._send(stream, {"type": ERROR, "code": code, "message": detail}),
                self._send_timeout,
            )
        except (OSError, RuntimeError, TimeoutError) as exc:
            # The stream is already gone; the error was a courtesy.
            _logger.info("could not report %s to the peer: %r", code, exc)


class SyncHub:
    """Fan-out of accepted changes to every open session (section 6.3)."""

    def __init__(self, store: SyncStore, *, on_applied: AppliedHook | None = None) -> None:
        """Bind the hub to the canonical store.

        Arguments:
            store: The canonical change log Mac-side writes are applied to.
            on_applied: Awaited once for each published change the log accepted
                as the winner and each cascade tombstone it triggered, with the
                same semantics as :class:`SyncSession`'s hook. A hook that raises
                is logged and does not fail the publish.
        """
        self._store = store
        self._on_applied = on_applied
        self._sessions: list[SyncSession] = []
        self._ordering = asyncio.Lock()
        self._owner: asyncio.Task[Any] | None = None
        self._writes: set[asyncio.Future[Any]] = set()

    @property
    def store(self) -> SyncStore:
        """The canonical change log this hub publishes to."""
        return self._store

    @property
    def sessions(self) -> tuple[SyncSession, ...]:
        """The currently open sessions, in registration order."""
        return tuple(self._sessions)

    def register(self, session: SyncSession) -> None:
        """Add a session to the fan-out for the life of its stream."""
        self._sessions.append(session)

    def unregister(self, session: SyncSession) -> None:
        """Remove a session whose stream has ended."""
        if session in self._sessions:
            self._sessions.remove(session)

    def track(self, write: asyncio.Future[Any]) -> None:
        """Keep a detached write alive until it finishes, so :meth:`aclose` can wait."""
        self._writes.add(write)
        write.add_done_callback(self._writes.discard)

    async def aclose(self) -> None:
        """Wait for every detached write to finish (for an orderly shutdown)."""
        while self._writes:
            writes = list(self._writes)
            await asyncio.gather(*writes, return_exceptions=True)
            # A gather over futures that are all done completes without yielding to
            # the loop, so their discard callbacks would never run: drop them here.
            self._writes.difference_update(writes)

    async def wait_idle(self) -> None:
        """Wait until no detached write is running, without closing the hub.

        A key rotation (issue #468) calls this once the sessions are stopped, so a
        phone push or publish that outlived its caller has finished before the store
        is rewritten.
        """
        while True:
            pending = [w for w in self._writes if not w.done()]
            if not pending:
                return
            await asyncio.wait(pending)

    @contextlib.asynccontextmanager
    async def ordering(self) -> AsyncIterator[None]:
        """Hold the lock that orders apply-through-enqueue across writers.

        Applies run on worker threads, so two writers' coroutines can resume in
        either order; without this lock the one holding the higher seq could queue
        its live batch first, and a stream that broke between the two would leave
        the phone with a cursor above a change it never received. It is held across
        the apply, the ``on_applied`` hook, and the *enqueue* of each session's
        batch, and never across a peer's network write (each session's writer task
        does that), so a stalled phone cannot hold up another writer.

        The lock is not re-entrant. A hook runs under it, so a hook must not call
        :meth:`publish` (that raises :class:`RuntimeError` rather than hang), and
        it must keep blocking work off the event loop (``asyncio.to_thread``),
        since the loop it blocks is every session's.

        Raises:
            RuntimeError: If the current task already holds the lock.
        """
        self.refuse_reentry()
        task = asyncio.current_task()
        async with self._ordering:
            self._owner = task
            try:
                yield
            finally:
                self._owner = None

    def refuse_reentry(self) -> None:
        """Raise if the current task holds the ordering lock, rather than let it hang.

        A caller that hands a publish to another task (to finish it even if the
        caller is cancelled) must call this first: the spawned task is not the lock
        holder, so the hub's own check cannot see the re-entry, and the spawned
        publish would wait forever on a lock its caller is holding.

        Raises:
            RuntimeError: If the current task holds the lock (an ``on_applied``
                hook, or a caller inside :meth:`ordering`).
        """
        task = asyncio.current_task()
        if task is not None and self._owner is task:
            raise RuntimeError("the current task already holds the SyncHub ordering lock")

    async def publish(self, change: Change) -> ApplyResult:
        """Apply one Mac-side change and stream it to every open session.

        This is the entry point for the Mac's own writes: the agent loop appending
        a message, the mac-app renaming a chat, a tool toggle flipped locally. The
        change goes through the same LWW rule as a pushed one, so a Mac write that
        loses to a newer phone write is dropped rather than forced.

        Once started the write runs to completion even if the caller is cancelled
        (a REST handler on client disconnect, say): the worker thread commits the
        seq regardless, so the hook and the fan-out must follow or the change would
        sit in the log unmirrored and unstreamed.

        Arguments:
            change: The Mac-side change, already stamped with ``updated_at`` and
                ``updated_by``.

        Returns:
            The store's :class:`ApplyResult`.

        Raises:
            RuntimeError: If called from an ``on_applied`` hook (see :meth:`ordering`).
            ChangeTooLargeError: If the change, once sequenced, would not fit a
                ``batch`` frame. Nothing is written: a record no batch can carry
                would sit in the log and never reach a phone.
        """
        self.refuse_reentry()
        if not _fits_a_batch(change):
            raise ChangeTooLargeError(
                f"sync change {change.entity} {change.id} is too large for a batch frame "
                f"({BATCH_BYTE_BUDGET} bytes); it was not written"
            )
        write = asyncio.ensure_future(self._publish(change))
        self.track(write)
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            # The caller is gone, so nobody will see a failure: log it here.
            write.add_done_callback(_log_orphaned)
            raise

    async def _publish(self, change: Change) -> ApplyResult:
        """Apply, mirror and fan out one change under the ordering lock."""
        async with self.ordering():
            result = await asyncio.to_thread(self._store.apply_change, change)
            if result.status != "applied":
                return result
            applied = _by_seq([_sequenced(change, result.seq), *result.cascade])
            await _notify_applied(self._on_applied, applied)
            await self.broadcast(applied)
        return result

    async def broadcast(self, changes: list[Change], exclude: SyncSession | None = None) -> None:
        """Stream already-applied changes to every session but ``exclude``.

        Arguments:
            changes: The applied, sequenced changes to stream.
            exclude: A session not to send to, normally the one that pushed them.
        """
        if not changes:
            return
        # Chunked once for every session: the runs do not depend on the session.
        chunks = _chunk_by_bytes(changes)
        for session in list(self._sessions):
            if session is exclude:
                continue
            await session.send_chunks(chunks)


def _wire_size(change: Change) -> int:
    """The bytes one change adds to a ``batch`` frame (its JSON plus the separator)."""
    return len(json.dumps(change.to_wire())) + 2


def _fits_a_batch(change: Change) -> bool:
    """Whether the change, once the log gives it a seq, fits a ``batch`` on its own."""
    return _wire_size(replace(change, seq=_MAX_SEQ)) <= BATCH_BYTE_BUDGET


def _error_for(exc: Exception) -> tuple[ErrorCode, str]:
    """Map the exception that ended a live session to its section 5.8 error frame."""
    if isinstance(exc, FrameTooLargeError):
        # A frame past the ceiling has its own code, and the stream is desynced past
        # it either way, so the session ends (sections 2.1, 5.8).
        return "frame_too_large", str(exc)
    if isinstance(exc, PushTooLargeError):
        return "push_too_large", str(exc)
    if isinstance(exc, ProtocolError):
        # A malformed frame (bad JSON, a non-object body, a push whose changes are
        # not an array) is a protocol error, not a crash: report it and close.
        return "bad_request", str(exc)
    # Anything else is ours, not the peer's: a store fault (a locked database, a
    # serialization failure, a bug raising ValueError) must not end the session
    # mute, since without an answer the phone cannot tell which of its pushed
    # changes landed. `push` is idempotent under LWW, so the retry after its
    # reconnect is safe (section 5.8's `internal`).
    _logger.error("sync session failed", exc_info=exc)
    return "internal", "the canonical store failed"


def _ack_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fit one push's results into its single ``push_ack`` frame (section 5.6).

    Every result is sent, in order. The list is sized without winners first; if
    even that is over the budget (ids the size of the frame, which only a hostile
    push carries), each result's id and reason are clipped. Then each ``stale``
    result keeps its winner in push order while the frame stays within the
    budget. Once one does not fit, no later result carries a winner, so the
    winners kept are always the first ones. A stale result without its winner
    leaves the phone's record dirty, and a later push heals it.
    """
    bare = [{key: value for key, value in result.items() if key != "winner"} for result in results]
    used = sum(_result_size(result) for result in bare)
    if used > BATCH_BYTE_BUDGET:
        _logger.warning(
            "sync push_ack of %d results is %d bytes without winners; clipping ids and reasons",
            len(bare),
            used,
        )
        bare = [_clipped(result) for result in bare]
        results = [{**result, **clipped} for result, clipped in zip(results, bare, strict=True)]
        used = sum(_result_size(result) for result in bare)
    fitted: list[dict[str, Any]] = []
    omitted: list[str] = []
    for result, stripped in zip(results, bare, strict=True):
        if "winner" in result and not omitted:
            extra = _result_size(result) - _result_size(stripped)
            if used + extra <= BATCH_BYTE_BUDGET:
                used += extra
                fitted.append(result)
                continue
        if "winner" in result:
            omitted.append(result["id"])
        fitted.append(stripped)
    if omitted:
        _logger.warning(
            "sync push_ack omitted %d winners, first id %s: the ack had no room for them",
            len(omitted),
            omitted[0],
        )
    return fitted


def _result_size(result: dict[str, Any]) -> int:
    """The bytes one result adds to a ``push_ack`` frame (its JSON plus the separator)."""
    return len(json.dumps(result)) + 2


def _clipped(result: dict[str, Any]) -> dict[str, Any]:
    """Return a result with its id and reason clipped to their caps."""
    clipped = dict(result)
    clipped["id"] = str(result.get("id", ""))[:MAX_RESULT_ID]
    if "reason" in clipped:
        clipped["reason"] = str(clipped["reason"])[:MAX_RESULT_REASON]
    return clipped


def _chunk_by_bytes(changes: list[Change]) -> list[list[Change]]:
    """Split changes into runs that each fit one frame, preserving order.

    A single change larger than the frame limit cannot be sent at all. Push and
    publish refuse one, so this is a backstop for a log written some other way: it
    is logged and omitted rather than wedging the session in a loop of failed sends.
    """
    chunks: list[list[Change]] = []
    current: list[Change] = []
    used = 0
    for change in changes:
        size = _wire_size(change)
        if size > BATCH_BYTE_BUDGET:
            _logger.error(
                "sync change %s %s is %d bytes, over the frame limit; it cannot be sent",
                change.entity,
                change.id,
                size,
            )
            continue
        if current and used + size > BATCH_BYTE_BUDGET:
            chunks.append(current)
            current, used = [], 0
        current.append(change)
        used += size
    if current:
        chunks.append(current)
    return chunks


async def _close(stream: SyncStreamLike) -> None:
    """Close gracefully, falling back to an abort if the peer will not let it finish."""
    try:
        await asyncio.wait_for(stream.aclose(), CLOSE_TIMEOUT_S)
    except (TimeoutError, OSError):
        stream.abort()


def _settle(written: asyncio.Future[None] | None) -> None:
    """Release whoever waits on a queued reply, whether or not it was written."""
    if written is not None and not written.done():
        written.set_result(None)


def _log_orphaned(write: asyncio.Future[Any]) -> None:
    """Log the failure of a detached write whose caller was cancelled."""
    if write.cancelled():
        return
    exc = write.exception()
    if exc is not None:
        _logger.error("a sync write failed after its caller was cancelled", exc_info=exc)


def _by_seq(changes: list[Change]) -> list[Change]:
    """Order applied changes by the seq the log assigned (stable for equal seqs)."""
    return sorted(changes, key=lambda change: change.seq or 0)


async def _notify_applied(hook: AppliedHook | None, changes: list[Change]) -> None:
    """Run the applied hook for each change, logging a fault instead of raising."""
    if hook is None:
        return
    for change in changes:
        try:
            await hook(change)
        except Exception:
            _logger.exception("sync on_applied hook failed for %s %s", change.entity, change.id)


def _needs_full_resync(
    *, peer_epoch: object, epoch: str, cursor: int, head: int, gc_watermark: int
) -> bool:
    """Decide whether the phone must discard its mirror and pull from zero.

    Three conditions force it (sections 5.2, 8, 9.2): the phone synced against a
    different store epoch (including never having synced), its cursor is above the
    Mac's head (it saw a store that was later restored), or its cursor predates the
    tombstone GC horizon, so deletes it never saw are already collected. A cursor
    exactly at the watermark is fine: the phone applied that collected delete, it
    just cannot be replayed one below.
    """
    if peer_epoch != epoch:
        return True
    if cursor > head:
        return True
    return cursor < gc_watermark


def _batch(changes: list[Change], *, next_cursor: int, has_more: bool) -> dict[str, Any]:
    """Build a ``batch`` message from applied changes (section 5.4).

    Arguments:
        changes: The changes to carry, ascending by ``seq``.
        next_cursor: The cursor the phone stores after applying them, which the
            caller decides: the seq of the last record the batch passed, which for
            a pull page can be a record skipped as too large (so an empty page may
            still advance it), and the client's own cursor when it passed nothing.
        has_more: Whether changes exist above ``next_cursor`` right now.
    """
    return {
        "type": BATCH,
        "changes": [change.to_wire() for change in changes],
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


def _push_result(change: Change, outcome: ApplyResult) -> dict[str, Any]:
    """Build one ``push_ack`` result for a pushed change (section 5.6)."""
    if outcome.status == "applied":
        return {"id": change.id, "status": "applied", "seq": outcome.seq}
    if outcome.status == "stale":
        result: dict[str, Any] = {"id": change.id, "status": "stale"}
        if outcome.winner is not None:
            result["winner"] = outcome.winner.to_wire()
        return result
    return {"id": change.id, "status": "rejected", "reason": outcome.reason}


def _sequenced(change: Change, seq: int | None) -> Change:
    """Return the change as the Mac emits it: the same record carrying its seq."""
    return Change(
        entity=change.entity,
        id=change.id,
        op=change.op,
        updated_at=change.updated_at,
        updated_by=change.updated_by,
        seq=seq,
        fields=None if change.is_delete else dict(change.fields or {}),
    )


def _decode(payload: bytes) -> dict[str, Any]:
    """Decode one frame body into a message, or raise :class:`ProtocolError`."""
    try:
        message = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        # A body nested past the decoder's recursion limit is as malformed as one
        # that does not parse; neither is a fault of ours.
        raise ProtocolError(f"sync frame is not valid JSON: {exc}") from exc
    if not isinstance(message, dict):
        raise ProtocolError("sync frame is not a JSON object")
    return message


def _raw_id(raw: object) -> str:
    """Return the id of a malformed pushed change so it can still be answered."""
    if isinstance(raw, dict):
        candidate = raw.get("id")
        if isinstance(candidate, str):
            return candidate[:MAX_RESULT_ID]
    return ""
