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
from collections.abc import Awaitable, Callable
from typing import Any

from orchestrator import sync
from orchestrator.sync import (
    BATCH,
    ERROR,
    HELLO,
    HELLO_ACK,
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


class SyncSession:
    """One phone's sync session over an attached ``sotto/sync/1`` stream."""

    def __init__(
        self,
        store: SyncStore,
        *,
        device_id: str,
        hub: SyncHub | None = None,
        on_applied: AppliedHook | None = None,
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
        """
        self._store = store
        self._device_id = device_id
        self._hub = hub
        self._on_applied = on_applied
        self._stream: SyncStreamLike | None = None
        self._write_lock = asyncio.Lock()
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
        """
        self._stream = stream
        try:
            if not await self._handshake(stream):
                return
            await self._run(stream)
        except FrameTooLargeError as exc:
            # A frame past the ceiling has its own code, and the stream is desynced
            # past it either way, so the session ends (sections 2.1, 5.8).
            await self._send_error(stream, "frame_too_large", str(exc))
        except ValueError as exc:
            # A malformed frame (bad JSON, a non-object body, an invalid record) is
            # a protocol error, not a crash: report it and close.
            await self._send_error(stream, "bad_request", str(exc))
        except Exception:
            # A store fault (a locked database, a serialization failure) must not
            # end the session mute: without an answer the phone cannot tell which
            # of its pushed changes landed. `push` is idempotent under LWW, so the
            # retry after its reconnect is safe (section 5.8's `internal`).
            _logger.exception("sync session failed")
            await self._send_error(stream, "internal", "the canonical store failed")
        finally:
            if self._hub is not None:
                self._hub.unregister(self)
            self._stream = None
            await stream.aclose()

    async def send_live(self, changes: list[Change]) -> None:
        """Push a server-initiated batch to this session (section 6.3).

        Silently skipped while the phone is still draining its initial pulls: a
        live batch carries a ``next_cursor``, and the phone advances its cursor to
        it, so streaming ahead of the drain would strand every change in between.
        The drain the phone is already running picks the change up instead.

        A closed or broken stream is logged and dropped rather than raised: the
        phone reconnects and pulls from its durable cursor, so a lost live batch
        costs a round trip, never data.

        Arguments:
            changes: The already-applied, already-sequenced changes to stream.
        """
        stream = self._stream
        if stream is None or not changes:
            return
        if not self._caught_up:
            self._live_skipped = True
            return
        try:
            await self._send(
                stream, _batch(changes, next_cursor=changes[-1].seq or 0, has_more=False)
            )
        except (OSError, RuntimeError) as exc:
            # A lost batch is not recoverable by the next one: the log is
            # compacted, so this change's row now sits below whatever cursor a
            # later batch would hand the phone. Stop streaming and drop the
            # stream; the phone reconnects and re-drains from its durable cursor.
            _logger.info("sync stream failed mid-batch, ending live delivery: %s", exc)
            self._caught_up = False
            self._stream = None
            await stream.aclose()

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
        while True:
            self._live_skipped = False
            head, epoch, gc_watermark = await asyncio.to_thread(self._log_position)
            if not self._live_skipped:
                break
            # A change landed inside the read and was skipped (this session was
            # not caught up), so `head` may sit below it. Read again rather than
            # report a head the phone would then trust over a change it never got.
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
        await self._send(
            stream,
            {
                "type": HELLO_ACK,
                "protocol_version": SYNC_PROTOCOL_VERSION,
                "device_id": self._device_id,
                "epoch": epoch,
                "full_resync": full_resync,
                "head": head,
            },
        )
        return True

    def _log_position(self) -> tuple[int, str, int]:
        """Read ``(head, epoch, gc_watermark)`` in one worker-thread hop."""
        return self._store.head(), self._store.epoch(), self._store.gc_watermark()

    def _page(self, since: int, limit: int) -> tuple[list[Change], int, bool]:
        """Read one pull page and whether the log holds more past it.

        An empty page holds the client's cursor where it is: the phone stores
        ``next_cursor`` verbatim, so anything else would move it over changes it
        has not applied (or, from a live cursor, rewind it to the start of the log).
        ``has_more`` asks the log, not ``head``: ``head`` is a monotonic counter,
        and collecting a tombstone that held the newest seq leaves it above every
        surviving row, which would tell the phone to pull again forever.
        """
        changes = self._store.changes_since(since, limit)
        next_cursor = changes[-1].seq or since if changes else since
        return changes, next_cursor, bool(self._store.changes_since(next_cursor, 1))

    async def _run(self, stream: SyncStreamLike) -> None:
        """Dispatch messages until the peer closes the stream."""
        while (message := await self._recv(stream)) is not None:
            match message.get("type"):
                case sync.PULL:
                    await self._handle_pull(stream, message)
                case sync.PUSH:
                    await self._handle_push(stream, message)
                case sync.PING:
                    await self._send(stream, {"type": PONG, "t": message.get("t")})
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

    async def _handle_pull(self, stream: SyncStreamLike, message: dict[str, Any]) -> None:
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
            # head. Set here, its live batch queues behind this one on the write
            # lock and arrives in order.
            self._caught_up = True
        await self._send(stream, _batch(changes, next_cursor=next_cursor, has_more=has_more))

    async def _handle_push(self, stream: SyncStreamLike, message: dict[str, Any]) -> None:
        """Apply one ``push`` and answer per change (sections 5.5, 5.6, 9.1)."""
        raw_changes = message.get("changes")
        if not isinstance(raw_changes, list):
            await self._send_error(stream, "bad_request", "push.changes must be an array")
            return

        # With a hub, the hub's ordering lock is held from the first apply until the
        # batch is queued on every session, so two writers' live batches reach a
        # phone in the order their seqs were assigned.
        guard = self._hub.ordering() if self._hub is not None else contextlib.nullcontext()
        async with guard:
            await self._apply_push(stream, raw_changes)

    async def _apply_push(self, stream: SyncStreamLike, raw_changes: list[Any]) -> None:
        """Apply, mirror, acknowledge and fan out one push (caller holds the hub guard)."""
        results: list[dict[str, Any]] = []
        accepted: list[Change] = []
        cascaded: list[Change] = []
        for raw in raw_changes:
            try:
                change = Change.from_wire(raw)
            except ChangeError as exc:
                results.append({"id": _raw_id(raw), "status": "rejected", "reason": str(exc)})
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
            outcome = await asyncio.to_thread(self._store.apply_change, change)
            results.append(_push_result(change, outcome))
            if outcome.status == "applied":
                accepted.append(_sequenced(change, outcome.seq))
                cascaded.extend(outcome.cascade)

        # Mirrored before the ack so a fault writing the ack cannot leave an
        # applied change unmirrored; a hook fault never blocks the ack itself.
        # In seq order: a cascade tombstone seq-ordered below a later pushed
        # change must reach the hook (and every batch) before it, or a projection
        # would delete a row the log keeps.
        ordered = _by_seq(accepted + cascaded)
        await _notify_applied(self._on_applied, ordered)
        await self._send(stream, {"type": PUSH_ACK, "results": results})

        # The pusher already holds its own changes, but not the cascade the Mac
        # performed on its behalf, so that comes straight back (section 9.1 and the
        # section 11 transcript). It goes through the same drain gate as any live
        # batch: a phone that pushed before draining pulls the cascade instead of
        # being handed a cursor above everything it has not seen.
        if cascaded:
            await self.send_live(_by_seq(cascaded))
        if self._hub is not None and ordered:
            await self._hub.broadcast(ordered, exclude=self)

    async def _recv(self, stream: SyncStreamLike) -> dict[str, Any] | None:
        """Read and decode one message, or None at a clean end of stream."""
        payload = await stream.recv_frame()
        if payload is None:
            return None
        message = json.loads(payload)
        if not isinstance(message, dict):
            raise ValueError("sync frame is not a JSON object")
        return message

    async def _send(self, stream: SyncStreamLike, message: dict[str, Any]) -> None:
        """Serialize and write one message, serialized against live batches."""
        payload = json.dumps(message).encode("utf-8")
        async with self._write_lock:
            await stream.send_frame(payload)

    async def _send_error(self, stream: SyncStreamLike, code: ErrorCode, detail: str) -> None:
        """Send one ``error`` message before the stream closes (section 5.8)."""
        await self._send(stream, {"type": ERROR, "code": code, "message": detail})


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

    def ordering(self) -> asyncio.Lock:
        """Return the lock that orders apply-through-enqueue across writers.

        Applies run on worker threads, so two writers' coroutines can resume in
        either order; without this lock the one holding the higher seq could queue
        its live batch first, and a stream that broke between the two would leave
        the phone with a cursor above a change it never received. Held across the
        apply, the ``on_applied`` hook, and the fan-out, so a hook must not call
        :meth:`publish` (the lock is not re-entrant).
        """
        return self._ordering

    async def publish(self, change: Change) -> ApplyResult:
        """Apply one Mac-side change and stream it to every open session.

        This is the entry point for the Mac's own writes: the agent loop appending
        a message, the mac-app renaming a chat, a tool toggle flipped locally. The
        change goes through the same LWW rule as a pushed one, so a Mac write that
        loses to a newer phone write is dropped rather than forced.

        Arguments:
            change: The Mac-side change, already stamped with ``updated_at`` and
                ``updated_by``.

        Returns:
            The store's :class:`ApplyResult`.
        """
        async with self._ordering:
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
        for session in list(self._sessions):
            if session is exclude:
                continue
            await session.send_live(changes)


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
            caller decides: the last change's ``seq`` for a non-empty batch, and
            the client's own cursor for an empty one.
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


def _raw_id(raw: object) -> str:
    """Return the id of a malformed pushed change so it can still be answered."""
    if isinstance(raw, dict):
        candidate = raw.get("id")
        if isinstance(candidate, str):
            return candidate
    return ""
