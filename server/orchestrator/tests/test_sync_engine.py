# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The Mac-side sync session (docs/specs/sync.md sections 5, 6, 10).

Everything runs against an in-memory :class:`FakeSyncStream` standing in for the
iroh ``sotto/sync/1`` stream, so a whole session (hello, pull, push, live batch,
ping) is driven with no sidecar and no peer. The canonical store under the
session is the in-memory backend; the SQL backends are covered by the shared
store contract in ``test_sync_store_contract.py``.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import replace
from typing import Any

import pytest

from orchestrator.sync import SYNC_PROTOCOL_VERSION, Change, FrameTooLargeError
from orchestrator.sync_engine import SyncHub, SyncSession
from orchestrator.sync_store import InMemorySyncStore

MAC = "bb" * 32
PHONE = "aa" * 32
PROJECT_ID = "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f"
CHAT_ID = "0190d3a0-1111-7000-8000-000000000001"
MESSAGE_ID = "0190d3a0-2222-7000-8000-000000000002"


class FakeSyncStream:
    """An in-memory duplex standing in for one peer's sync stream."""

    def __init__(self, peer_device_id: str = PHONE) -> None:
        """Start with an empty inbound queue and no frames sent."""
        self._peer_device_id = peer_device_id
        self._inbound: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.sizes: list[int] = []
        self.closed = False

    @property
    def peer_device_id(self) -> str:
        """The verified peer identity the sidecar delivered at attach time."""
        return self._peer_device_id

    async def send_frame(self, payload: bytes) -> None:
        """Record one outbound frame body."""
        self.sizes.append(len(payload))
        self.sent.append(json.loads(payload))

    async def recv_frame(self) -> bytes | None:
        """Return the next queued inbound frame, or None at end of stream."""
        return await self._inbound.get()

    async def aclose(self) -> None:
        """Mark the stream closed."""
        self.closed = True

    def abort(self) -> None:
        """Close abruptly, which also unblocks a pending read."""
        self.closed = True
        self.end()

    def push(self, message: dict[str, Any]) -> None:
        """Queue one inbound message from the phone."""
        self._inbound.put_nowait(json.dumps(message).encode())

    def end(self) -> None:
        """Queue a clean end of stream."""
        self._inbound.put_nowait(None)

    def of_type(self, type_: str) -> list[dict[str, Any]]:
        """Every sent message of one type, in order."""
        return [m for m in self.sent if m["type"] == type_]


def _message(updated_at: int = 1200, content: str = "hello") -> dict[str, Any]:
    """A pushed message change (no seq, section 5.5)."""
    return {
        "entity": "message",
        "id": MESSAGE_ID,
        "op": "upsert",
        "updated_at": updated_at,
        "updated_by": PHONE,
        "fields": {
            "chat_id": CHAT_ID,
            "role": "user",
            "content": content,
            "created_at": updated_at,
        },
    }


def _chat_change(updated_at: int = 1100, project_id: str | None = None) -> Change:
    """A Mac-side chat upsert."""
    return Change(
        entity="chat",
        id=CHAT_ID,
        op="upsert",
        updated_at=updated_at,
        updated_by=MAC,
        fields={"project_id": project_id, "title": "Planning", "created_at": updated_at},
    )


def _session(store: InMemorySyncStore | None = None, hub: SyncHub | None = None) -> SyncSession:
    """Build a session over a store, defaulting to a fresh in-memory one."""
    return SyncSession(store or InMemorySyncStore(), device_id=MAC, hub=hub)


async def _serve(session: SyncSession, stream: FakeSyncStream) -> None:
    """Serve the queued script to completion, failing fast on a hang."""
    stream.end()
    await asyncio.wait_for(session.serve(stream), timeout=5)


async def test_hello_is_acked_with_epoch_and_head() -> None:
    """Section 5.2: hello_ack carries the Mac device id, epoch, and head."""
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": SYNC_PROTOCOL_VERSION,
            "device_id": PHONE,
            "cursor": 0,
            "epoch": None,
        }
    )

    await _serve(session, stream)

    ack = stream.of_type("hello_ack")[0]
    assert ack["protocol_version"] == SYNC_PROTOCOL_VERSION
    assert ack["device_id"] == MAC
    assert ack["epoch"] == store.epoch()
    assert ack["head"] == store.head() == 1
    # A first-ever sync (null epoch) resyncs from zero by definition.
    assert ack["full_resync"] is True


async def test_a_matching_epoch_and_cursor_resume_incrementally() -> None:
    """A phone with the current epoch and an in-range cursor is not resynced."""
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": SYNC_PROTOCOL_VERSION,
            "device_id": PHONE,
            "cursor": 1,
            "epoch": store.epoch(),
        }
    )

    await _serve(session, stream)
    assert stream.of_type("hello_ack")[0]["full_resync"] is False


@pytest.mark.parametrize("cursor", [2, 5])
async def test_a_cursor_ahead_of_head_forces_a_full_resync(cursor: int) -> None:
    """Section 5.2: a cursor above head means the phone synced another store."""
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": SYNC_PROTOCOL_VERSION,
            "device_id": PHONE,
            "cursor": cursor,
            "epoch": store.epoch(),
        }
    )

    await _serve(session, stream)
    assert stream.of_type("hello_ack")[0]["full_resync"] is True


async def test_a_foreign_epoch_forces_a_full_resync() -> None:
    """Section 8: an epoch mismatch is the DB-restore safety net."""
    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": SYNC_PROTOCOL_VERSION,
            "device_id": PHONE,
            "cursor": 0,
            "epoch": "0190c000-0000-7000-8000-00000000dead",
        }
    )

    await _serve(session, stream)
    assert stream.of_type("hello_ack")[0]["full_resync"] is True


async def test_a_cursor_below_the_gc_watermark_forces_a_full_resync() -> None:
    """Section 9.2: a phone offline past the horizon cannot resume incrementally."""
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    store.apply_change(
        Change(
            entity="message",
            id=MESSAGE_ID,
            op="upsert",
            updated_at=900_000,
            updated_by=MAC,
            fields={"chat_id": CHAT_ID, "role": "user", "content": "gone", "created_at": 900_000},
        )
    )
    store.apply_change(
        Change(entity="message", id=MESSAGE_ID, op="delete", updated_at=1_000_000, updated_by=MAC)
    )
    store.gc_tombstones(now_ms=1_000_000 + 100 * 86_400_000)
    assert store.gc_watermark() == 3

    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": SYNC_PROTOCOL_VERSION,
            "device_id": PHONE,
            "cursor": 1,
            "epoch": store.epoch(),
        }
    )

    await _serve(session, stream)
    assert stream.of_type("hello_ack")[0]["full_resync"] is True


async def test_a_higher_protocol_version_is_refused_with_an_error() -> None:
    """Section 13: an unsupported protocol_version is an error, then a close."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 2, "device_id": PHONE, "cursor": 0})

    await _serve(session, stream)

    error = stream.of_type("error")[0]
    assert error["code"] == "protocol_version"
    assert stream.of_type("hello_ack") == []
    assert stream.closed


async def test_a_first_frame_that_is_not_hello_is_a_bad_request() -> None:
    """The phone drives the session; anything before hello is a protocol error."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "pull", "since": 0})

    await _serve(session, stream)

    assert stream.of_type("error")[0]["code"] == "bad_request"
    assert stream.closed


async def test_a_non_object_frame_is_a_bad_request() -> None:
    """A frame that is not a JSON object closes the session with bad_request."""
    session = _session()
    stream = FakeSyncStream()
    stream._inbound.put_nowait(b"[1,2,3]")

    await _serve(session, stream)

    assert stream.of_type("error")[0]["code"] == "bad_request"


async def test_an_oversized_frame_reports_its_own_error_code() -> None:
    """Section 5.8: a frame past the 8 MiB ceiling closes with frame_too_large."""

    class OversizedStream(FakeSyncStream):
        """A stream whose next read trips the frame ceiling."""

        async def recv_frame(self) -> bytes | None:
            """Raise as the real framing does when a length prefix is too large."""
            raise FrameTooLargeError("sync frame exceeds the 8 MiB maximum")

    session = _session()
    stream = OversizedStream()

    await asyncio.wait_for(session.serve(stream), timeout=5)

    assert stream.of_type("error")[0]["code"] == "frame_too_large"
    assert stream.closed


async def test_pull_returns_an_ascending_batch_with_a_next_cursor() -> None:
    """Section 5.4: a batch is ascending by seq and carries next_cursor/has_more."""
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    store.apply_change(
        Change(
            entity="message",
            id=MESSAGE_ID,
            op="upsert",
            updated_at=1300,
            updated_by=MAC,
            fields={"chat_id": CHAT_ID, "role": "assistant", "content": "ok", "created_at": 1300},
        )
    )
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "pull", "since": 0, "limit": 500})

    await _serve(session, stream)

    batch = stream.of_type("batch")[0]
    assert [c["seq"] for c in batch["changes"]] == [1, 2]
    assert batch["next_cursor"] == 2
    assert batch["has_more"] is False
    # Every emitted change carries its seq (section 4).
    assert all("seq" in c for c in batch["changes"])


async def test_pull_pages_with_has_more() -> None:
    """A capped batch reports has_more so the phone pulls again immediately."""
    store = InMemorySyncStore()
    for index in range(3):
        store.apply_change(
            Change(
                entity="chat",
                id=f"0190d3a0-1111-7000-8000-00000000000{index}",
                op="upsert",
                updated_at=1000 + index,
                updated_by=MAC,
                fields={"project_id": None, "title": f"c{index}", "created_at": 1000},
            )
        )
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "pull", "since": 0, "limit": 2})
    stream.push({"type": "pull", "since": 2, "limit": 2})

    await _serve(session, stream)

    first, second = stream.of_type("batch")
    assert [c["seq"] for c in first["changes"]] == [1, 2]
    assert first["next_cursor"] == 2
    assert first["has_more"] is True
    assert [c["seq"] for c in second["changes"]] == [3]
    assert second["has_more"] is False


async def test_an_empty_pull_holds_the_cursor() -> None:
    """A caught-up pull returns no changes and echoes the cursor unchanged."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "pull", "since": 0})

    await _serve(session, stream)

    batch = stream.of_type("batch")[0]
    assert batch["changes"] == []
    assert batch["next_cursor"] == 0
    assert batch["has_more"] is False


async def test_an_empty_pull_from_a_live_cursor_does_not_rewind_it() -> None:
    """A caught-up phone's empty batch echoes its own cursor, never zero.

    The phone stores next_cursor verbatim after applying a batch (section 5.4), so
    answering 0 to a caught-up pull would rewind it to the beginning of the log.
    """
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": 1,
            "epoch": store.epoch(),
        }
    )
    stream.push({"type": "pull", "since": 1})

    await _serve(session, stream)

    batch = stream.of_type("batch")[0]
    assert batch["changes"] == []
    assert batch["next_cursor"] == 1
    assert batch["has_more"] is False


async def test_push_acks_applied_stale_and_rejected_per_change() -> None:
    """Section 5.6: exactly one result per pushed change, keyed by id."""
    store = InMemorySyncStore()
    store.apply_change(
        Change(
            entity="message",
            id=MESSAGE_ID,
            op="upsert",
            updated_at=2000,
            updated_by=MAC,
            fields={
                "chat_id": CHAT_ID,
                "role": "assistant",
                "content": "mac wins",
                "created_at": 1,
            },
        )
    )
    session = _session(store)
    stream = FakeSyncStream()
    fresh = dict(_message(), id=CHAT_ID)
    fresh["entity"] = "chat"
    fresh["fields"] = {"project_id": None, "title": "Grocery list", "created_at": 1200}
    malformed = dict(_message(), entity="playlist", id="0190d3a0-4444-7000-8000-000000000004")

    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [fresh, _message(updated_at=1500), malformed]})

    await _serve(session, stream)

    results = {r["id"]: r for r in stream.of_type("push_ack")[0]["results"]}
    assert results[CHAT_ID]["status"] == "applied"
    assert results[CHAT_ID]["seq"] == 2

    stale = results[MESSAGE_ID]
    assert stale["status"] == "stale"
    assert stale["winner"]["fields"]["content"] == "mac wins"
    assert stale["winner"]["seq"] == 1

    rejected = results["0190d3a0-4444-7000-8000-000000000004"]
    assert rejected["status"] == "rejected"
    assert rejected["reason"]
    # One result per pushed change, no more and no fewer (section 5.6).
    assert len(stream.of_type("push_ack")[0]["results"]) == 3


async def test_a_pushed_delete_broadcasts_its_cascade() -> None:
    """Section 9.1 and the section 11 transcript: the cascade follows the ack."""
    store = InMemorySyncStore()
    store.apply_change(
        Change(
            entity="project",
            id=PROJECT_ID,
            op="upsert",
            updated_at=1000,
            updated_by=MAC,
            fields={"name": "Work", "instructions": "", "tool_overrides": {}, "created_at": 1000},
        )
    )
    store.apply_change(_chat_change(project_id=PROJECT_ID))
    session = _session(store)
    stream = FakeSyncStream()
    # A phone that has drained to head, which is the order section 10 prescribes.
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": 2,
            "epoch": store.epoch(),
        }
    )
    stream.push(
        {
            "type": "push",
            "changes": [
                {
                    "entity": "project",
                    "id": PROJECT_ID,
                    "op": "delete",
                    "updated_at": 1719500070000,
                    "updated_by": PHONE,
                }
            ],
        }
    )

    await _serve(session, stream)

    ack = stream.of_type("push_ack")[0]["results"][0]
    assert ack["status"] == "applied"
    cascade = stream.of_type("batch")[0]
    assert [c["id"] for c in cascade["changes"]] == [CHAT_ID]
    assert cascade["changes"][0]["op"] == "delete"
    assert cascade["next_cursor"] == store.head()


async def test_ping_is_answered_with_the_same_timestamp() -> None:
    """Section 5.7: pong echoes the ping's t so the phone can measure the link."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "ping", "t": 1719500000000})

    await _serve(session, stream)

    assert stream.of_type("pong")[0]["t"] == 1719500000000


async def test_an_unknown_message_type_is_ignored() -> None:
    """Section 13: a peer may send additive types; they never tear the link down."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "telemetry", "payload": {}})
    stream.push({"type": "ping", "t": 7})

    await _serve(session, stream)

    assert stream.of_type("error") == []
    assert stream.of_type("pong")[0]["t"] == 7


async def _await_message(stream: FakeSyncStream, type_: str, count: int = 1) -> dict[str, Any]:
    """Wait for the nth message of a type to be sent, then return it."""

    async def _wait() -> dict[str, Any]:
        while len(stream.of_type(type_)) < count:
            await asyncio.sleep(0.01)
        return stream.of_type(type_)[count - 1]

    return await asyncio.wait_for(_wait(), timeout=5)


async def _drain(stream: FakeSyncStream, batches: int = 1) -> None:
    """Drive the phone's initial drain: pull until a batch reports has_more false."""
    stream.push({"type": "pull", "since": 0})
    await _await_message(stream, "batch", batches)


async def test_live_mac_side_changes_stream_to_an_open_session() -> None:
    """Section 6.3: a change the Mac accepts is pushed to every open session."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})

    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")
    await _drain(stream)

    result = await hub.publish(_chat_change())
    assert result.status == "applied"
    live = await _await_message(stream, "batch", 2)

    stream.end()
    await asyncio.wait_for(serving, timeout=5)

    assert [c["id"] for c in live["changes"]] == [CHAT_ID]
    assert live["next_cursor"] == result.seq
    assert live["has_more"] is False


async def test_live_batches_wait_until_the_phone_has_drained() -> None:
    """Section 6.3: live streaming starts after the initial drain, not before.

    A live batch sent mid-drain would carry a next_cursor above changes the phone
    has not pulled yet, and the phone advances its cursor to next_cursor, so it
    would skip them for good. Until the session is caught up a live change is
    simply not streamed; the phone picks it up in the drain it is already doing.
    """
    store = InMemorySyncStore()
    hub = SyncHub(store)
    store.apply_change(_chat_change())
    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})

    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")

    # Mid-drain: the change is applied and sequenced, but not streamed.
    mid_drain = await hub.publish(
        Change(
            entity="message",
            id=MESSAGE_ID,
            op="upsert",
            updated_at=1500,
            updated_by=MAC,
            fields={"chat_id": CHAT_ID, "role": "assistant", "content": "mid", "created_at": 1500},
        )
    )
    assert mid_drain.status == "applied"
    assert stream.of_type("batch") == []

    # The drain picks it up, and from there live changes stream.
    await _drain(stream)
    assert [c["id"] for c in stream.of_type("batch")[0]["changes"]] == [CHAT_ID, MESSAGE_ID]

    await hub.publish(_chat_change(updated_at=2000))
    live = await _await_message(stream, "batch", 2)
    assert [c["id"] for c in live["changes"]] == [CHAT_ID]

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


async def test_a_pushed_change_is_broadcast_to_other_sessions_only() -> None:
    """A push is echoed to other peers, not back to the pusher (section 6.3)."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    pusher = FakeSyncStream(peer_device_id=PHONE)
    watcher = FakeSyncStream(peer_device_id="cc" * 32)
    pushing = SyncSession(store, device_id=MAC, hub=hub)
    watching = SyncSession(store, device_id=MAC, hub=hub)

    watcher.push({"type": "hello", "protocol_version": 1, "device_id": watcher.peer_device_id})
    watching_task = asyncio.create_task(watching.serve(watcher))
    await _await_message(watcher, "hello_ack")
    await _drain(watcher)

    pusher.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    pusher.push({"type": "push", "changes": [_message()]})
    await _serve(pushing, pusher)

    live = await _await_message(watcher, "batch", 2)
    watcher.end()
    await asyncio.wait_for(watching_task, timeout=5)

    assert [c["id"] for c in live["changes"]] == [MESSAGE_ID]
    # The pusher gets its ack, not an echo of its own change.
    assert pusher.of_type("batch") == []


class _ExplodingStore(InMemorySyncStore):
    """A store whose applies fail, standing in for a database fault."""

    def apply_change(self, change: Change) -> object:
        """Fail the way a locked or broken database would."""
        raise RuntimeError("the canonical store is unavailable")


async def test_a_store_fault_during_push_reports_internal_and_closes() -> None:
    """Section 5.8: a store fault is an `internal` error, not a silent teardown.

    Dying mid-push without an answer would leave the phone with no result for any
    change in the batch, so it could not tell applied from lost. The session says
    `internal` and closes; push is idempotent under LWW, so the phone's retry
    after reconnect is safe.
    """
    session = SyncSession(_ExplodingStore(), device_id=MAC)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message()]})

    await _serve(session, stream)

    assert stream.of_type("error")[0]["code"] == "internal"
    assert stream.closed


async def test_a_pull_settles_when_gc_collected_the_highest_seq_row() -> None:
    """`has_more` comes from the log, not from head, so a GC'd top row settles.

    head is a monotonic counter and a tombstone holding the newest seq can be
    collected (a long-offline phone's delete is stamped long ago), leaving head
    above every surviving seq. Deriving has_more from head would tell the phone
    to pull again forever, and the session would never start streaming live.
    """
    store = InMemorySyncStore()
    hub = SyncHub(store)
    store.apply_change(_chat_change())
    store.apply_change(
        Change(entity="message", id=MESSAGE_ID, op="delete", updated_at=1_000, updated_by=MAC)
    )
    store.gc_tombstones(now_ms=1_000 + 100 * 86_400_000)
    assert store.head() > 1

    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})

    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")
    await _drain(stream)

    batch = stream.of_type("batch")[0]
    assert [c["seq"] for c in batch["changes"]] == [1]
    assert batch["has_more"] is False

    # The drain settled, so live streaming is armed.
    await hub.publish(_chat_change(updated_at=5000))
    live = await _await_message(stream, "batch", 2)
    assert [c["id"] for c in live["changes"]] == [CHAT_ID]

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


async def test_a_change_published_during_the_final_batch_still_reaches_the_phone() -> None:
    """A change accepted while the drain's last batch is in flight is not lost.

    The window between building that batch and marking the session caught up is
    where a live change would fall through: dropped as "still draining", then
    never pulled because the phone believes it is at head.
    """
    store = InMemorySyncStore()
    hub = SyncHub(store)
    store.apply_change(_chat_change())

    class SlowStream(FakeSyncStream):
        """A stream whose next write takes long enough to race a Mac-side write."""

        def __init__(self) -> None:
            super().__init__()
            self.slow_next_send = False

        async def send_frame(self, payload: bytes) -> None:
            """Hold the write open so another task can publish during it."""
            if self.slow_next_send:
                self.slow_next_send = False
                await asyncio.sleep(0.05)
            await super().send_frame(payload)

    session = _session(store, hub=hub)
    stream = SlowStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})

    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")

    async def publish_mid_send() -> None:
        await asyncio.sleep(0.01)
        await hub.publish(
            Change(
                entity="message",
                id=MESSAGE_ID,
                op="upsert",
                updated_at=2000,
                updated_by=MAC,
                fields={
                    "chat_id": CHAT_ID,
                    "role": "assistant",
                    "content": "raced",
                    "created_at": 2000,
                },
            )
        )

    stream.slow_next_send = True
    stream.push({"type": "pull", "since": 0})
    racing = asyncio.create_task(publish_mid_send())

    live = await _await_message(stream, "batch", 2)
    await racing
    # The drain batch went first, then the raced change, so the phone's cursor
    # moves 0 -> 1 -> 2 with nothing skipped.
    assert [c["id"] for c in stream.of_type("batch")[0]["changes"]] == [CHAT_ID]
    assert [c["id"] for c in live["changes"]] == [MESSAGE_ID]

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


async def test_a_failed_live_send_stops_streaming_instead_of_skipping_changes() -> None:
    """A dropped live batch must not let the next one jump the phone's cursor.

    The log is compacted, so a change whose batch was lost is not replayed by a
    later batch: its row now sits below the cursor the phone stored from that
    later batch. The session stops streaming and closes, and the phone re-drains
    from its durable cursor on reconnect.
    """
    store = InMemorySyncStore()
    hub = SyncHub(store)

    class FlakyStream(FakeSyncStream):
        """A stream that fails exactly one send."""

        def __init__(self) -> None:
            super().__init__()
            self.fail_next_send = False

        async def send_frame(self, payload: bytes) -> None:
            """Fail the next write the way a broken transport would."""
            if self.fail_next_send:
                self.fail_next_send = False
                raise OSError("stream reset")
            await super().send_frame(payload)

    session = _session(store, hub=hub)
    stream = FlakyStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")
    await _drain(stream)

    stream.fail_next_send = True
    await hub.publish(_chat_change(updated_at=3000))
    await hub.publish(_chat_change(updated_at=4000))

    stream.end()
    await asyncio.wait_for(serving, timeout=5)

    # Only the drain's batch was delivered: the second change was not streamed
    # behind the lost one, so the phone's cursor never passed the change it missed.
    assert len(stream.of_type("batch")) == 1
    assert stream.of_type("batch")[0]["changes"] == []


async def test_a_cascade_is_not_streamed_to_a_phone_that_has_not_drained() -> None:
    """The cascade batch obeys the same drain gate as any other live batch.

    A phone that pushes before draining (section 5.5 says the Mac must not rely
    on order) would otherwise store a next_cursor from the cascade and skip every
    change below it.
    """
    store = InMemorySyncStore()
    store.apply_change(
        Change(
            entity="project",
            id=PROJECT_ID,
            op="upsert",
            updated_at=1000,
            updated_by=MAC,
            fields={"name": "Work", "instructions": "", "tool_overrides": {}, "created_at": 1000},
        )
    )
    store.apply_change(_chat_change(project_id=PROJECT_ID))
    session = _session(store)
    stream = FakeSyncStream()
    # cursor 0 against head 2: this phone has not drained anything yet.
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push(
        {
            "type": "push",
            "changes": [
                {
                    "entity": "project",
                    "id": PROJECT_ID,
                    "op": "delete",
                    "updated_at": 1719500070000,
                    "updated_by": PHONE,
                }
            ],
        }
    )

    await _serve(session, stream)

    assert stream.of_type("push_ack")[0]["results"][0]["status"] == "applied"
    assert stream.of_type("batch") == [], "an undrained phone pulls the cascade instead"


async def test_a_cursor_exactly_at_the_gc_watermark_resumes() -> None:
    """The horizon boundary: at the watermark the phone applied the last collected
    delete, so it can still resume; only below it is a delete unrecoverable.
    """
    store = InMemorySyncStore()
    store.apply_change(_chat_change())
    store.apply_change(
        Change(entity="message", id=MESSAGE_ID, op="delete", updated_at=1_000, updated_by=MAC)
    )
    store.gc_tombstones(now_ms=1_000 + 100 * 86_400_000)
    watermark = store.gc_watermark()
    assert watermark == 2

    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": watermark,
            "epoch": store.epoch(),
        }
    )

    await _serve(session, stream)
    assert stream.of_type("hello_ack")[0]["full_resync"] is False


async def test_a_malformed_push_entry_without_an_id_still_gets_a_result() -> None:
    """Section 5.6 promises one result per pushed change, id or no id."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [{"entity": "chat"}, "not-even-an-object"]})

    await _serve(session, stream)

    results = stream.of_type("push_ack")[0]["results"]
    assert len(results) == 2
    assert all(r["status"] == "rejected" and r["reason"] for r in results)


FOREIGN = "cc" * 32


async def test_push_with_foreign_updated_by_is_rejected() -> None:
    """A trusted peer may not stamp another device's id on a change it pushes.

    The `updated_by` is the LWW tiebreak, so accepting a claimed id would let one
    peer win every tie as another. The change is refused and the log is untouched.
    """
    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream(peer_device_id=PHONE)
    forged = dict(_message(), updated_by=FOREIGN)
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [forged, _message(updated_at=1300)]})

    await _serve(session, stream)

    results = stream.of_type("push_ack")[0]["results"]
    assert results[0] == {"id": MESSAGE_ID, "status": "rejected", "reason": "updated_by_mismatch"}
    # The honest change in the same push is unaffected, and only it reached the log.
    assert results[1]["status"] == "applied"
    assert store.head() == 1
    assert store.changes_since(0, 10)[0].updated_by == PHONE


async def test_a_rejected_forgery_changes_nothing_in_the_log() -> None:
    """The log is byte-for-byte unchanged by a push that only forges."""
    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream(peer_device_id=PHONE)
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [dict(_message(), updated_by=FOREIGN)]})

    await _serve(session, stream)

    assert store.head() == 0
    assert store.changes_since(0, 10) == []


def _project_and_chat(store: InMemorySyncStore) -> None:
    """Seed a project with one chat hanging off it."""
    store.apply_change(
        Change(
            entity="project",
            id=PROJECT_ID,
            op="upsert",
            updated_at=1000,
            updated_by=MAC,
            fields={"name": "Work", "instructions": "", "tool_overrides": {}, "created_at": 1000},
        )
    )
    store.apply_change(_chat_change(project_id=PROJECT_ID))


def _project_delete(updated_at: int = 1719500070000) -> dict[str, Any]:
    """A phone-pushed project delete."""
    return {
        "entity": "project",
        "id": PROJECT_ID,
        "op": "delete",
        "updated_at": updated_at,
        "updated_by": PHONE,
    }


async def test_on_applied_called_for_winners_and_cascades() -> None:
    """The hook sees the pushed winner (sequenced) and each cascade tombstone."""
    store = InMemorySyncStore()
    _project_and_chat(store)
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    session = SyncSession(store, device_id=MAC, on_applied=on_applied)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_project_delete()]})

    await _serve(session, stream)

    assert [(c.entity, c.id, c.op) for c in seen] == [
        ("project", PROJECT_ID, "delete"),
        ("chat", CHAT_ID, "delete"),
    ]
    assert all(c.seq is not None for c in seen)


async def test_on_applied_not_called_for_stale() -> None:
    """A change that lost LWW, or was rejected, never reaches the hook."""
    store = InMemorySyncStore()
    store.apply_change(
        Change(
            entity="message",
            id=MESSAGE_ID,
            op="upsert",
            updated_at=2000,
            updated_by=MAC,
            fields={"chat_id": CHAT_ID, "role": "assistant", "content": "mac", "created_at": 1},
        )
    )
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    session = SyncSession(store, device_id=MAC, on_applied=on_applied)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push(
        {
            "type": "push",
            "changes": [
                _message(updated_at=1500),
                dict(_message(updated_at=9000), updated_by=FOREIGN),
            ],
        }
    )

    await _serve(session, stream)

    assert [r["status"] for r in stream.of_type("push_ack")[0]["results"]] == [
        "stale",
        "rejected",
    ]
    assert seen == []


async def test_a_failing_on_applied_hook_does_not_end_the_session() -> None:
    """A hook fault is logged; the ack, the later frames, and the session go on."""
    store = InMemorySyncStore()

    async def on_applied(change: Change) -> None:
        raise RuntimeError("the mirror is broken")

    session = SyncSession(store, device_id=MAC, on_applied=on_applied)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message()]})
    stream.push({"type": "ping", "t": 7})

    await _serve(session, stream)

    assert stream.of_type("push_ack")[0]["results"][0]["status"] == "applied"
    assert stream.of_type("pong") == [{"type": "pong", "t": 7}]
    assert stream.of_type("error") == []


async def test_hub_publish_fires_on_applied_for_winner_and_cascade() -> None:
    """SyncHub.publish calls the hook the same way a session push does."""
    store = InMemorySyncStore()
    _project_and_chat(store)
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    hub = SyncHub(store, on_applied=on_applied)
    delete = Change(entity="project", id=PROJECT_ID, op="delete", updated_at=5000, updated_by=MAC)
    stale = Change(entity="project", id=PROJECT_ID, op="delete", updated_at=10, updated_by=MAC)

    await hub.publish(delete)
    await hub.publish(stale)

    assert [(c.entity, c.op) for c in seen] == [("project", "delete"), ("chat", "delete")]


class _SlowStore(InMemorySyncStore):
    """A store whose applies block the calling thread, like a locked database."""

    def apply_change(self, change: Change) -> Any:
        """Sleep, then apply."""
        time.sleep(0.2)
        return super().apply_change(change)


async def test_store_calls_do_not_block_the_loop() -> None:
    """A slow apply runs off the event loop, for a session push and a hub publish."""
    store = _SlowStore()
    hub = SyncHub(store)
    session = SyncSession(store, device_id=MAC, hub=hub)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message()]})

    worst = 0.0

    async def ticker() -> None:
        nonlocal worst
        for _ in range(40):
            started = time.perf_counter()
            await asyncio.sleep(0.005)
            worst = max(worst, time.perf_counter() - started - 0.005)

    # The ticker goes first so its timer is armed before the store call starts.
    await asyncio.gather(
        ticker(),
        _serve(session, stream),
        hub.publish(_chat_change()),
    )

    assert worst < 0.1
    assert stream.of_type("push_ack")[0]["results"][0]["status"] == "applied"


class _GatedReadStore(InMemorySyncStore):
    """A store whose second read of a pull parks after it has computed its answer."""

    def __init__(self) -> None:
        """Start ungated, with the gate events unset."""
        super().__init__()
        self.armed = False
        self.reads = 0
        self.parked = threading.Event()
        self.release = threading.Event()

    def changes_since(self, since: int, limit: int) -> list[Change]:
        """Answer from the log, then (when armed) hold the answer on the second read."""
        result = super().changes_since(since, limit)
        if self.armed:
            self.reads += 1
            if self.reads == 2:
                self.parked.set()
                self.release.wait(timeout=5)
        return result


async def test_a_change_accepted_while_a_pull_reads_off_the_loop_is_not_lost() -> None:
    """The pull's read runs on a worker thread, so a publish can land inside it.

    That change is not in the page, and it is dropped as "still draining" by
    `send_live`. The pull must therefore not tell the phone it is at head, or the
    change would never be pulled.
    """
    store = _GatedReadStore()
    hub = SyncHub(store)
    store.apply_change(_chat_change())
    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")

    store.armed = True
    stream.push({"type": "pull", "since": 0})
    await asyncio.wait_for(asyncio.to_thread(store.parked.wait, 5), timeout=5)
    await hub.publish(
        Change(
            entity="message",
            id=MESSAGE_ID,
            op="upsert",
            updated_at=2000,
            updated_by=MAC,
            fields={"chat_id": CHAT_ID, "role": "assistant", "content": "x", "created_at": 2000},
        )
    )
    store.release.set()

    first = await _await_message(stream, "batch")
    assert first["has_more"] is True
    store.armed = False
    stream.push({"type": "pull", "since": first["next_cursor"]})
    second = await _await_message(stream, "batch", 2)
    assert [c["id"] for c in second["changes"]] == [MESSAGE_ID]

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


async def test_hooks_and_broadcasts_run_in_seq_order_within_one_push() -> None:
    """A cascade tombstone must not be reordered after a later pushed change.

    Pushing [project delete, chat upsert newer than it] assigns seq 3 (project),
    4 (cascaded chat delete), 5 (chat upsert), and leaves the chat live at 5. A
    projection fed 3, 5, 4 would delete a row the log keeps, and a batch whose
    last change is seq 4 would put the watcher's cursor below the batch's highest.
    """
    store = InMemorySyncStore()
    _project_and_chat(store)
    seen: list[tuple[str, str, int | None]] = []

    async def on_applied(change: Change) -> None:
        seen.append((change.entity, change.op, change.seq))

    hub = SyncHub(store)
    watcher = FakeSyncStream(peer_device_id=FOREIGN)
    watching = SyncSession(store, device_id=MAC, hub=hub)
    watcher.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": FOREIGN,
            "cursor": 2,
            "epoch": store.epoch(),
        }
    )
    watching_task = asyncio.create_task(watching.serve(watcher))
    await _await_message(watcher, "hello_ack")

    chat_up = _chat_change(updated_at=1719500080000, project_id=PROJECT_ID).to_wire()
    chat_up.pop("seq", None)
    chat_up["updated_by"] = PHONE
    session = SyncSession(store, device_id=MAC, hub=hub, on_applied=on_applied)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": 2,
            "epoch": store.epoch(),
        }
    )
    stream.push({"type": "push", "changes": [_project_delete(), chat_up]})
    await _serve(session, stream)

    assert seen == [("project", "delete", 3), ("chat", "delete", 4), ("chat", "upsert", 5)]
    live = await _await_message(watcher, "batch")
    watcher.end()
    await asyncio.wait_for(watching_task, timeout=5)
    seqs = [c["seq"] for c in live["changes"]]
    assert seqs == [3, 4, 5]
    assert live["next_cursor"] == 5
    # The pusher gets its cascade straight back, also ascending.
    back = stream.of_type("batch")
    assert all(
        [c["seq"] for c in b["changes"]] == sorted(c["seq"] for c in b["changes"]) for b in back
    )


class _SlowAfterApplyStore(InMemorySyncStore):
    """A store whose apply returns late for one id, after the seq is assigned."""

    def __init__(self, slow_id: str) -> None:
        """Remember which id's apply lingers."""
        super().__init__()
        self._slow_id = slow_id

    def apply_change(self, change: Change) -> Any:
        """Apply, then (for the slow id) hold the worker thread before returning."""
        result = super().apply_change(change)
        if change.id == self._slow_id:
            time.sleep(0.15)
        return result


def _mac_message(message_id: str, updated_at: int) -> Change:
    """A Mac-side message upsert."""
    return Change(
        entity="message",
        id=message_id,
        op="upsert",
        updated_at=updated_at,
        updated_by=MAC,
        fields={"chat_id": CHAT_ID, "role": "assistant", "content": "m", "created_at": 1},
    )


async def test_concurrent_publishes_stream_in_seq_order() -> None:
    """Two publishes whose worker threads finish in reverse order still queue in order.

    The first publish takes seq 1 but its thread lingers; the second takes seq 2
    and would otherwise resume first, so a batch with next_cursor 2 could reach
    the phone ahead of seq 1 and a break between them would strand seq 1.
    """
    slow_id = "0190d3a0-2222-7000-8000-0000000000aa"
    fast_id = "0190d3a0-2222-7000-8000-0000000000bb"
    store = _SlowAfterApplyStore(slow_id)
    hub = SyncHub(store)
    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")
    await _drain(stream)

    first = asyncio.create_task(hub.publish(_mac_message(slow_id, 1000)))
    await asyncio.sleep(0.03)
    second = asyncio.create_task(hub.publish(_mac_message(fast_id, 1001)))
    await asyncio.gather(first, second)
    await _await_message(stream, "batch", 3)

    # The drain's empty batch first, then the live ones, ascending.
    assert [b["next_cursor"] for b in stream.of_type("batch")] == [0, 1, 2]

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


class _GatedHeadStore(InMemorySyncStore):
    """A store whose first head() read parks after computing its answer."""

    def __init__(self) -> None:
        """Start ungated."""
        super().__init__()
        self.armed = False
        self.reads = 0
        self.parked = threading.Event()
        self.release = threading.Event()

    def head(self) -> int:
        """Answer, then (when armed) hold the first answer so a publish can land."""
        value = super().head()
        if self.armed:
            self.reads += 1
            if self.reads == 1:
                self.parked.set()
                self.release.wait(timeout=5)
        return value


async def test_a_change_accepted_during_the_hello_read_is_not_lost() -> None:
    """A phone at head must not be told it is at head over a change it never got.

    The hello's log read runs off the loop. A publish landing inside it reaches
    no live stream (the phone is not caught up) and is above the head the ack
    would report, so the handshake re-reads until the position is stable.
    """
    store = _GatedHeadStore()
    hub = SyncHub(store)
    store.apply_change(_chat_change())
    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    store.armed = True
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": 1,
            "epoch": store.epoch(),
        }
    )
    serving = asyncio.create_task(session.serve(stream))
    await asyncio.wait_for(asyncio.to_thread(store.parked.wait, 5), timeout=5)
    await hub.publish(_mac_message(MESSAGE_ID, 2000))
    store.release.set()

    ack = await _await_message(stream, "hello_ack")
    assert ack["head"] == 2

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


class _StallingStream(FakeSyncStream):
    """A stream whose writes park once armed, like a flow-control-blocked peer."""

    def __init__(self, peer_device_id: str = PHONE) -> None:
        """Start unarmed, so the handshake and drain go through."""
        super().__init__(peer_device_id)
        self.stalled = False
        self.attempts = 0

    async def send_frame(self, payload: bytes) -> None:
        """Park forever when stalled, otherwise record the frame."""
        if self.stalled:
            self.attempts += 1
            await asyncio.Event().wait()
        await super().send_frame(payload)

    async def aclose(self) -> None:
        """Model a graceful close: it waits for the stalled write buffer to drain.

        CPython's selector transport defers connection_lost while its write buffer
        is non-empty, so `wait_closed` never returns and the reader stays blocked;
        only `abort` ends a stalled stream.
        """
        if self.stalled:
            await asyncio.Event().wait()
        await super().aclose()
        self.end()


async def _attach(session: SyncSession, stream: FakeSyncStream) -> asyncio.Task[None]:
    """Serve a stream in the background, through hello and the initial drain."""
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    task = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")
    await _drain(stream)
    return task


async def test_a_stalled_session_does_not_delay_another_push_or_a_publish() -> None:
    """The ordering lock covers apply and enqueue only, never a peer's network write."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    stalled_stream = _StallingStream(peer_device_id=FOREIGN)
    stalled = SyncSession(store, device_id=MAC, hub=hub, send_timeout=60)
    stalled_task = await _attach(stalled, stalled_stream)
    stalled_stream.stalled = True

    other_stream = FakeSyncStream(peer_device_id=PHONE)
    other = SyncSession(store, device_id=MAC, hub=hub)
    other_task = await _attach(other, other_stream)

    await asyncio.wait_for(hub.publish(_mac_message("0190d3a0-2222-7000-8000-0000000000c1", 1)), 1)
    other_stream.push({"type": "push", "changes": [_message()]})
    await asyncio.wait_for(_await_message(other_stream, "push_ack"), 1)
    await asyncio.wait_for(hub.publish(_mac_message("0190d3a0-2222-7000-8000-0000000000c2", 2)), 1)

    # The stalled writer is parked in its first send, and nothing else waited on it.
    assert stalled_stream.attempts == 1
    for stream, task in ((other_stream, other_task), (stalled_stream, stalled_task)):
        stream.end()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_session_whose_queue_overflows_is_dropped_and_others_stay_ordered() -> None:
    """A full per-session queue closes that session; everyone else keeps ascending order."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    stalled_stream = _StallingStream(peer_device_id=FOREIGN)
    stalled = SyncSession(store, device_id=MAC, hub=hub, send_timeout=60, queue_limit=2)
    stalled_task = await _attach(stalled, stalled_stream)
    stalled_stream.stalled = True
    other_stream = FakeSyncStream(peer_device_id=PHONE)
    other = SyncSession(store, device_id=MAC, hub=hub)
    other_task = await _attach(other, other_stream)

    for n in range(6):
        await asyncio.wait_for(
            hub.publish(_mac_message(f"0190d3a0-2222-7000-8000-0000000000d{n}", n + 1)), 1
        )

    await asyncio.wait_for(asyncio.shield(stalled_task), 5)
    assert stalled_stream.closed
    await _await_message(other_stream, "batch", 7)
    cursors = [b["next_cursor"] for b in other_stream.of_type("batch")]
    assert cursors == sorted(cursors) and cursors[-1] == 6
    other_stream.end()
    await asyncio.wait_for(other_task, 5)


async def test_a_send_that_does_not_complete_in_time_drops_the_session() -> None:
    """A peer that accepts no bytes within the send timeout is closed."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    stream = _StallingStream()
    session = SyncSession(store, device_id=MAC, hub=hub, send_timeout=0.05)
    task = await _attach(session, stream)
    stream.stalled = True

    await hub.publish(_mac_message(MESSAGE_ID, 1))

    await asyncio.wait_for(task, 5)
    assert stream.closed
    assert hub.sessions == ()


async def test_a_push_over_the_change_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """An oversized push is an error frame and a close, and applies nothing."""
    monkeypatch.setattr("orchestrator.sync_engine.MAX_PUSH_CHANGES", 2)
    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message(updated_at=n) for n in range(1, 4)]})

    await _serve(session, stream)

    assert stream.of_type("error")[0]["code"] == "push_too_large"
    assert stream.of_type("push_ack") == []
    assert store.head() == 0


async def test_the_hello_reread_is_capped_and_leaves_the_session_undrained() -> None:
    """A log that keeps moving cannot hold the handshake in a loop."""
    store = _CallbackHeadStore()
    hub = SyncHub(store)
    store.apply_change(_chat_change())
    loop = asyncio.get_running_loop()
    counter = iter(range(100))

    def publish_one() -> None:
        n = next(counter)
        asyncio.run_coroutine_threadsafe(
            hub.publish(_mac_message(f"0190d3a0-2222-7000-8000-0000000000e{n:x}", 10 + n)), loop
        ).result(5)

    store.after_head = publish_one
    session = _session(store, hub=hub)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": 1,
            "epoch": store.epoch(),
        }
    )
    serving = asyncio.create_task(session.serve(stream))
    ack = await _await_message(stream, "hello_ack")

    assert store.head_reads == 3
    # The head of the last read, taken before the third publish landed.
    assert ack["head"] == 3
    store.after_head = None
    await hub.publish(_mac_message("0190d3a0-2222-7000-8000-0000000000f0", 99))
    await asyncio.sleep(0.05)
    # Not caught up: nothing is streamed until the phone pulls.
    assert stream.of_type("batch") == []

    stream.end()
    await asyncio.wait_for(serving, timeout=5)


class _CallbackHeadStore(InMemorySyncStore):
    """A store that runs a callback in the worker thread after each head() read."""

    def __init__(self) -> None:
        """Start with no callback."""
        super().__init__()
        self.after_head: Any = None
        self.head_reads = 0

    def head(self) -> int:
        """Answer, then (when set) run the callback so a write lands mid-read."""
        value = super().head()
        if self.after_head is not None:
            self.head_reads += 1
            self.after_head()
        return value


class _FailingAckStream(FakeSyncStream):
    """A stream whose write of the push_ack fails, as a broken pusher link would."""

    async def send_frame(self, payload: bytes) -> None:
        """Fail on the ack."""
        if json.loads(payload)["type"] == "push_ack":
            raise OSError("connection reset")
        await super().send_frame(payload)


async def test_a_pusher_that_breaks_on_its_ack_does_not_strand_other_sessions() -> None:
    """The fan-out is queued before the ack is written, so a lost ack loses nothing."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    watcher = FakeSyncStream(peer_device_id=FOREIGN)
    watching = SyncSession(store, device_id=MAC, hub=hub)
    watching_task = await _attach(watching, watcher)

    pusher = _FailingAckStream(peer_device_id=PHONE)
    pushing = SyncSession(store, device_id=MAC, hub=hub)
    pusher.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    pusher.push({"type": "push", "changes": [_message()]})
    await _serve(pushing, pusher)

    live = await _await_message(watcher, "batch", 2)
    assert [c["id"] for c in live["changes"]] == [MESSAGE_ID]
    watcher.end()
    await asyncio.wait_for(watching_task, 5)


async def test_a_hook_that_publishes_raises_instead_of_hanging() -> None:
    """The ordering lock is not re-entrant, so the guard turns a deadlock into an error."""
    store = InMemorySyncStore()
    caught: list[BaseException] = []
    hub: SyncHub

    async def on_applied(change: Change) -> None:
        try:
            await hub.publish(_mac_message("0190d3a0-2222-7000-8000-0000000000aa", 5000))
        except RuntimeError as exc:
            caught.append(exc)

    hub = SyncHub(store, on_applied=on_applied)
    await asyncio.wait_for(hub.publish(_mac_message(MESSAGE_ID, 1)), 2)
    assert len(caught) == 1

    # The same guard covers a session's push, whose hook runs under the same lock.
    caught.clear()
    session = SyncSession(store, device_id=MAC, hub=hub, on_applied=on_applied)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message(updated_at=7000)]})
    await _serve(session, stream)
    assert len(caught) == 1


async def test_a_cancelled_publish_still_runs_the_hook_and_the_broadcast() -> None:
    """The worker thread commits the seq whether or not the caller is still waiting."""
    store = _SlowStore()
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    hub = SyncHub(store, on_applied=on_applied)
    watcher = FakeSyncStream(peer_device_id=FOREIGN)
    watching = SyncSession(store, device_id=MAC, hub=hub)
    watching_task = await _attach(watching, watcher)

    publishing = asyncio.create_task(hub.publish(_chat_change()))
    await asyncio.sleep(0.05)
    publishing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await publishing

    live = await _await_message(watcher, "batch", 2)
    assert [c["id"] for c in live["changes"]] == [CHAT_ID]
    assert [c.id for c in seen] == [CHAT_ID]
    watcher.end()
    await asyncio.wait_for(watching_task, 5)


async def test_a_dropped_stalled_session_finishes_over_a_real_socket() -> None:
    """Over a real transport, a graceful close hangs on a stalled peer; the drop aborts.

    The peer never reads, so the kernel buffers fill and the write buffer stays
    non-empty. `wait_closed` would wait on it forever; the session must abort the
    transport so the reader unblocks, the writer task ends, and `serve` returns.
    """
    import socket

    from orchestrator.sidecar.client import ControlAttachInfo, SyncStream
    from orchestrator.sync import read_frame, write_frame

    ours, theirs = socket.socketpair()
    reader, writer = await asyncio.open_connection(sock=ours)
    peer_reader, peer_writer = await asyncio.open_connection(sock=theirs)
    stream = SyncStream(reader, writer, ControlAttachInfo(node_id=PHONE, direct=True, alpn="x"))
    store = InMemorySyncStore()
    hub = SyncHub(store)
    session = SyncSession(store, device_id=MAC, hub=hub, send_timeout=0.3)
    serving = asyncio.create_task(session.serve(stream))

    await write_frame(
        peer_writer, json.dumps({"type": "hello", "protocol_version": 1, "cursor": 0}).encode()
    )
    assert json.loads(await read_frame(peer_reader) or b"")["type"] == "hello_ack"
    await write_frame(peer_writer, json.dumps({"type": "pull", "since": 0}).encode())
    assert json.loads(await read_frame(peer_reader) or b"")["type"] == "batch"
    # From here the peer reads nothing.
    big = "x" * (1024 * 1024)
    for n in range(12):
        message = _mac_message(f"0190d3a0-2222-7000-8000-0000000000{n:02x}", n + 1)
        assert message.fields is not None
        message.fields["content"] = big
        await hub.publish(message)

    await asyncio.wait_for(serving, timeout=5)
    assert session._writer is None
    assert hub.sessions == ()
    peer_writer.transport.abort()


async def test_a_cancelled_serve_over_a_stalled_peer_does_not_hang() -> None:
    """Cancelling a session whose peer is stalled aborts rather than waiting to close."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    stream = _StallingStream()
    session = SyncSession(store, device_id=MAC, hub=hub, send_timeout=60)
    task = await _attach(session, stream)
    stream.stalled = True
    await hub.publish(_mac_message(MESSAGE_ID, 1))

    task.cancel()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)
    assert stream.closed


async def test_a_push_cancelled_mid_apply_still_hooks_and_broadcasts() -> None:
    """The seq commits on the worker thread, so the hook and fan-out must still run."""
    store = _SlowStore()
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    hub = SyncHub(store)
    watcher = FakeSyncStream(peer_device_id=FOREIGN)
    watching = SyncSession(store, device_id=MAC, hub=hub)
    watching_task = await _attach(watching, watcher)

    pusher = FakeSyncStream(peer_device_id=PHONE)
    pushing = SyncSession(store, device_id=MAC, hub=hub, on_applied=on_applied)
    pusher.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    pusher.push({"type": "push", "changes": [_message()]})
    serving = asyncio.create_task(pushing.serve(pusher))
    await _await_message(pusher, "hello_ack")
    await asyncio.sleep(0.05)
    serving.cancel()
    await asyncio.gather(serving, return_exceptions=True)

    live = await _await_message(watcher, "batch", 2)
    assert [c["id"] for c in live["changes"]] == [MESSAGE_ID]
    assert [c.id for c in seen] == [MESSAGE_ID]
    watcher.end()
    await asyncio.wait_for(watching_task, 5)


class _FailingSlowStore(InMemorySyncStore):
    """A store whose apply lingers and then fails, after the caller has gone."""

    def apply_change(self, change: Change) -> Any:
        """Sleep, then fail."""
        time.sleep(0.1)
        raise RuntimeError("late store failure")


async def test_an_orphaned_publish_failure_is_logged_and_aclose_waits(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A cancelled caller's failed write is logged, and hub.aclose awaits pending writes."""
    hub = SyncHub(_FailingSlowStore())
    publishing = asyncio.create_task(hub.publish(_chat_change()))
    await asyncio.sleep(0.02)
    publishing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await publishing

    with caplog.at_level("ERROR", logger="orchestrator.sync_engine"):
        await asyncio.wait_for(hub.aclose(), timeout=5)
        await asyncio.sleep(0)

    assert any("late store failure" in (r.exc_text or "") for r in caplog.records)
    assert hub._writes == set()


async def test_the_writer_is_cancelled_even_if_the_flush_is_interrupted() -> None:
    """A second cancellation during a clean-end flush must not leak the writer task."""
    store = InMemorySyncStore()
    stream = _StallingStream()
    session = SyncSession(store, device_id=MAC, send_timeout=60)
    task = await _attach(session, stream)
    stream.stalled = True
    session.enqueue({"type": "pong", "t": 1})
    await asyncio.sleep(0.02)
    writer = session._writer
    assert writer is not None

    stopping = asyncio.create_task(session._stop_writer(flush=True))
    await asyncio.sleep(0.02)
    stopping.cancel()
    await asyncio.gather(stopping, return_exceptions=True)

    assert writer.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _big_message(n: int, megabytes: int) -> Change:
    """A Mac-side message whose content is about `megabytes` MiB."""
    message = _mac_message(f"0190d3a0-2222-7000-8000-0000000001{n:02x}", n + 1)
    assert message.fields is not None
    message.fields["content"] = "y" * (megabytes * 1024 * 1024)
    return message


async def test_live_batches_are_split_to_fit_the_frame_ceiling() -> None:
    """Three 3 MiB changes in one fan-out cannot share one 8 MiB frame."""
    from orchestrator.sync import MAX_SYNC_FRAME

    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream()
    stream.push(
        {
            "type": "hello",
            "protocol_version": 1,
            "device_id": PHONE,
            "cursor": 0,
            "epoch": store.epoch(),
        }
    )
    serving = asyncio.create_task(session.serve(stream))
    await _await_message(stream, "hello_ack")
    changes = []
    for n in range(3):
        change = _big_message(n, 3)
        result = store.apply_change(change)
        changes.append(replace(change, seq=result.seq))
    await session.send_live(changes)
    await _await_message(stream, "batch", 2)
    await asyncio.sleep(0.05)

    batches = stream.of_type("batch")
    assert len(batches) >= 2
    assert all(size <= MAX_SYNC_FRAME for size in stream.sizes)
    assert [c["seq"] for b in batches for c in b["changes"]] == [1, 2, 3]
    assert [b["next_cursor"] for b in batches][-1] == 3
    stream.end()
    await asyncio.wait_for(serving, 5)


async def test_pull_pages_are_trimmed_to_the_frame_ceiling() -> None:
    """A page of large records stops at the byte budget and reports has_more."""
    from orchestrator.sync import MAX_SYNC_FRAME

    store = InMemorySyncStore()
    for n in range(3):
        store.apply_change(_big_message(n, 3))
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "pull", "since": 0})
    stream.push({"type": "pull", "since": 2})

    await _serve(session, stream)

    first, second = stream.of_type("batch")
    assert [c["seq"] for c in first["changes"]] == [1, 2]
    assert first["next_cursor"] == 2 and first["has_more"] is True
    assert [c["seq"] for c in second["changes"]] == [3]
    assert second["has_more"] is False
    assert all(size <= MAX_SYNC_FRAME for size in stream.sizes)


class _GatedStream(FakeSyncStream):
    """A stream whose writes wait on a gate the test opens and closes."""

    def __init__(self, peer_device_id: str = PHONE) -> None:
        """Start with the gate open."""
        super().__init__(peer_device_id)
        self.gate = asyncio.Event()
        self.gate.set()
        self.waiting = 0

    async def send_frame(self, payload: bytes) -> None:
        """Wait for the gate, then record the frame."""
        if not self.gate.is_set():
            self.waiting += 1
            await self.gate.wait()
        await super().send_frame(payload)


async def test_the_error_frame_is_the_last_frame_before_close() -> None:
    """Messages still queued when the error is raised go out first; the error is last."""
    store = InMemorySyncStore()
    session = SyncSession(store, device_id=MAC, send_timeout=60)
    stream = _GatedStream()
    serving = await _attach(session, stream)
    stream.gate.clear()
    # The first ack parks the writer in its send; the second stays in the queue.
    stream.push({"type": "push", "changes": [_message(updated_at=1300)]})
    stream.push({"type": "push", "changes": [_message(updated_at=1400)]})
    stream._inbound.put_nowait(b"[1, 2]")
    stream.push({"type": "ping", "t": 1})
    await asyncio.sleep(0.05)
    assert stream.waiting == 1
    assert len(stream.of_type("push_ack")) == 0
    stream.gate.set()

    stream.end()
    await asyncio.wait_for(serving, timeout=5)

    assert [m["type"] for m in stream.sent[-3:]] == ["push_ack", "push_ack", "error"]
    assert stream.sent[-1]["code"] == "bad_request"
    assert stream.of_type("pong") == []


async def test_a_push_too_large_for_a_batch_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """A change no batch could carry is refused at push time and never reaches the log."""
    monkeypatch.setattr("orchestrator.sync_engine.BATCH_BYTE_BUDGET", 1024)
    store = InMemorySyncStore()
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    session = SyncSession(store, device_id=MAC, on_applied=on_applied)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push(
        {"type": "push", "changes": [_message(content="z" * 2048), _message(updated_at=1300)]}
    )

    await _serve(session, stream)

    results = stream.of_type("push_ack")[0]["results"]
    assert results[0] == {"id": MESSAGE_ID, "status": "rejected", "reason": "too_large"}
    assert results[1]["status"] == "applied"
    assert store.head() == 1
    assert [c.updated_at for c in seen] == [1300]
    assert stream.of_type("error") == []


async def test_a_push_that_fits_only_without_its_seq_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The size check counts the seq the Mac adds before it sends the change on."""
    pushed = Change.from_wire(_message(content="z" * 500))
    unsequenced = len(json.dumps(pushed.to_wire())) + 2
    monkeypatch.setattr("orchestrator.sync_engine.BATCH_BYTE_BUDGET", unsequenced + 5)
    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message(content="z" * 500)]})

    await _serve(session, stream)

    assert stream.of_type("push_ack")[0]["results"][0]["reason"] == "too_large"
    assert store.head() == 0


async def test_publishing_a_change_too_large_for_a_batch_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Mac-side write no batch could carry is refused before the log sees it."""
    from orchestrator.sync_engine import ChangeTooLargeError

    monkeypatch.setattr("orchestrator.sync_engine.BATCH_BYTE_BUDGET", 1024)
    store = InMemorySyncStore()
    seen: list[Change] = []

    async def on_applied(change: Change) -> None:
        seen.append(change)

    hub = SyncHub(store, on_applied=on_applied)
    big = _mac_message(MESSAGE_ID, 1)
    assert big.fields is not None
    big.fields["content"] = "z" * 2048

    with pytest.raises(ChangeTooLargeError, match="too large"):
        await hub.publish(big)

    assert store.head() == 0
    assert seen == []


class _ResettingStream(_StallingStream):
    """A stalled stream whose abort makes pending and later I/O fail like a real one."""

    def __init__(self, peer_device_id: str = PHONE) -> None:
        """Start unaborted."""
        super().__init__(peer_device_id)
        self.aborted = False
        self.sends_after_abort = 0

    async def send_frame(self, payload: bytes) -> None:
        """Fail once aborted, otherwise behave as the stalling stream."""
        if self.aborted:
            self.sends_after_abort += 1
            raise ConnectionResetError("transport aborted")
        await super().send_frame(payload)

    async def recv_frame(self) -> bytes | None:
        """Raise the read error an aborted transport surfaces."""
        payload = await super().recv_frame()
        if self.aborted:
            raise asyncio.IncompleteReadError(b"", 4)
        return payload

    def abort(self) -> None:
        """Abort: wake the reader into an error rather than a clean end."""
        self.aborted = True
        super().abort()


async def test_a_dropped_session_ends_quietly(caplog: pytest.LogCaptureFixture) -> None:
    """The read error an aborted transport raises is the drop, not a session failure."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    stream = _ResettingStream()
    session = SyncSession(store, device_id=MAC, hub=hub, send_timeout=0.05)
    task = await _attach(session, stream)
    stream.stalled = True

    with caplog.at_level("DEBUG", logger="orchestrator.sync_engine"):
        await hub.publish(_mac_message(MESSAGE_ID, 1))
        await asyncio.wait_for(task, 5)

    assert stream.aborted
    assert stream.sends_after_abort == 0
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "WARNING")]
    assert hub.sessions == ()


@pytest.mark.parametrize("request_type", ["hello", "pull", "ping"])
async def test_a_peer_that_stops_reading_a_reply_is_dropped(request_type: str) -> None:
    """hello_ack, a pull's batch and pong are bounded by the send timeout too."""
    store = InMemorySyncStore()
    stream = _StallingStream()
    session = SyncSession(store, device_id=MAC, send_timeout=0.05)
    if request_type == "hello":
        stream.stalled = True
        stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
        task = asyncio.create_task(session.serve(stream))
    else:
        task = await _attach(session, stream)
        stream.stalled = True
        stream.push({"type": request_type, "since": 0, "t": 1})

    await asyncio.wait_for(task, 2)
    assert stream.closed
    assert stream.attempts == 1


async def test_a_push_whose_changes_are_not_an_array_ends_the_session() -> None:
    """Section 5.8: the bad_request error is the last frame; nothing is served after it."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": "not an array"})
    stream.push({"type": "ping", "t": 3})

    await _serve(session, stream)

    assert stream.sent[-1]["type"] == "error"
    assert stream.sent[-1]["code"] == "bad_request"
    assert stream.of_type("pong") == []


async def test_a_fan_out_sizes_each_change_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chunking a broadcast measures each change once, however many sessions there are."""
    from orchestrator import sync_engine

    calls = 0
    real = sync_engine._wire_size

    def counting(change: Change) -> int:
        nonlocal calls
        calls += 1
        return real(change)

    store = InMemorySyncStore()
    hub = SyncHub(store)
    attached = []
    for peer in (PHONE, FOREIGN, MAC):
        stream = FakeSyncStream(peer_device_id=peer)
        session = SyncSession(store, device_id=MAC, hub=hub)
        attached.append((stream, await _attach(session, stream)))
    changes = []
    for n in range(4):
        change = _mac_message(f"0190d3a0-2222-7000-8000-0000000002{n:02x}", n + 1)
        changes.append(replace(change, seq=store.apply_change(change).seq))
    monkeypatch.setattr(sync_engine, "_wire_size", counting)

    await hub.broadcast(changes)

    assert calls == len(changes)
    for stream, task in attached:
        await _await_message(stream, "batch", 2)
        stream.end()
        await asyncio.wait_for(task, 5)


async def test_a_session_serves_only_one_stream() -> None:
    """A session is single-use: a second serve is refused rather than reusing its state."""
    session = _session()
    first = FakeSyncStream()
    first.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    await _serve(session, first)

    second = FakeSyncStream()
    second.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    with pytest.raises(RuntimeError, match="one stream"):
        await _serve(session, second)
    assert second.sent == []


async def test_a_pipelined_request_waits_until_the_previous_reply_is_written() -> None:
    """Replies keep request-reply backpressure: a peer cannot pile pull pages up unread."""
    store = InMemorySyncStore()
    session = SyncSession(store, device_id=MAC, send_timeout=60)
    stream = _GatedStream()
    serving = await _attach(session, stream)
    stream.gate.clear()
    for _ in range(3):
        stream.push({"type": "pull", "since": 0})
    await asyncio.sleep(0.05)

    # The first reply is parked in the writer; the next pulls have not been read.
    assert stream.waiting == 1
    assert session._outbox.qsize() == 0
    assert stream._inbound.qsize() == 2
    stream.gate.set()
    stream.end()
    await asyncio.wait_for(serving, timeout=5)
    assert len(stream.of_type("batch")) == 4


async def test_a_push_buffered_behind_a_stalled_reply_is_not_applied_after_the_drop() -> None:
    """Once dropped, frames still buffered on the aborted stream are not dispatched."""
    store = InMemorySyncStore()
    stream = _StallingStream()
    session = SyncSession(store, device_id=MAC, send_timeout=0.05)
    task = await _attach(session, stream)
    stream.stalled = True
    # The pong stalls and drops the session; the push and pull are already buffered.
    stream.push({"type": "ping", "t": 1})
    stream.push({"type": "push", "changes": [_message(updated_at=1300)]})
    stream.push({"type": "pull", "since": 0})

    await asyncio.wait_for(task, 2)

    assert store.head() == 0
    assert stream.attempts == 1


def _stale_push(message_id: str) -> dict[str, Any]:
    """A pushed message change older than the Mac's copy of it."""
    return {
        "entity": "message",
        "id": message_id,
        "op": "upsert",
        "updated_at": 5000,
        "updated_by": PHONE,
        "fields": {"chat_id": CHAT_ID, "role": "user", "content": "old", "created_at": 1},
    }


def _store_with_big_winners(count: int, size: int) -> tuple[InMemorySyncStore, list[str]]:
    """A log holding `count` Mac-side messages of about `size` bytes, newer than any push."""
    store = InMemorySyncStore()
    ids = []
    for n in range(count):
        message = _mac_message(f"0190d3a0-2222-7000-8000-0000000003{n:02x}", 10_000)
        assert message.fields is not None
        message.fields["content"] = "w" * size
        store.apply_change(message)
        ids.append(message.id)
    return store, ids


async def test_a_push_gets_exactly_one_ack_within_the_frame_ceiling() -> None:
    """One push gets one ack: winners are kept in push order while the frame has room.

    Stale results carry the Mac's winners, so the results for a large push could
    outgrow the frame ceiling. The phone accepts exactly one ack per push, so past
    the room the frame has, a stale result goes without its winner (sync.md 5.6).
    """
    from orchestrator.sync import MAX_SYNC_FRAME

    store, ids = _store_with_big_winners(3, 3 * 1024 * 1024)
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_stale_push(i) for i in ids]})

    await _serve(session, stream)

    acks = stream.of_type("push_ack")
    assert len(acks) == 1
    assert all(size <= MAX_SYNC_FRAME for size in stream.sizes)
    results = acks[0]["results"]
    assert [r["id"] for r in results] == ids
    assert all(r["status"] == "stale" for r in results)
    # The first two winners fit; the third would overflow, so it is left out.
    assert [r["winner"]["id"] for r in results[:2]] == ids[:2]
    assert results[2] == {"id": ids[2], "status": "stale"}


async def test_winners_past_the_ack_budget_are_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Winners fill the one ack in push order; once one does not fit, none follow."""
    monkeypatch.setattr("orchestrator.sync_engine.BATCH_BYTE_BUDGET", 4096)
    store, ids = _store_with_big_winners(6, 1500)
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_stale_push(i) for i in ids]})

    await _serve(session, stream)

    acks = stream.of_type("push_ack")
    assert len(acks) == 1
    results = acks[0]["results"]
    assert [r["id"] for r in results] == ids
    assert all(r["status"] == "stale" for r in results)
    with_winner = [r for r in results if "winner" in r]
    assert 0 < len(with_winner) < len(ids)
    # The winners kept are the first ones; once the room is spent none follow.
    assert results[: len(with_winner)] == with_winner
    assert all(size <= 4096 + 128 for size in stream.sizes[1:])


async def test_a_winner_too_large_for_any_frame_is_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale result whose winner alone overflows a frame is sent without it."""
    store, ids = _store_with_big_winners(1, 3000)
    monkeypatch.setattr("orchestrator.sync_engine.BATCH_BYTE_BUDGET", 2048)
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_stale_push(ids[0])]})

    await _serve(session, stream)

    assert stream.of_type("push_ack")[0]["results"] == [{"id": ids[0], "status": "stale"}]


class _ValueErrorStore(InMemorySyncStore):
    """A store whose apply fails with a ValueError, as a buggy backend might."""

    def apply_change(self, change: Change) -> Any:
        """Fail."""
        raise ValueError("store bug")


async def test_an_unexpected_value_error_is_internal_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only protocol violations are bad_request; a store ValueError is an internal fault."""
    session = _session(_ValueErrorStore())
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_message()]})

    with caplog.at_level("ERROR", logger="orchestrator.sync_engine"):
        await _serve(session, stream)

    assert stream.sent[-1]["code"] == "internal"
    assert any("store bug" in (r.exc_text or "") for r in caplog.records)


async def test_a_frame_that_is_not_json_is_a_bad_request() -> None:
    """Undecodable bytes are a protocol violation, answered bad_request."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream._inbound.put_nowait(b"{not json")

    await _serve(session, stream)

    assert stream.sent[-1]["code"] == "bad_request"


async def test_deeply_nested_json_is_a_bad_request() -> None:
    """A frame nested past the decoder's recursion limit is a protocol violation."""
    session = _session()
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream._inbound.put_nowait(b"[" * 200_000)

    await _serve(session, stream)

    assert stream.sent[-1]["type"] == "error"
    assert stream.sent[-1]["code"] == "bad_request"


async def test_a_malformed_frame_buffered_behind_a_drop_is_not_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Once dropped, a malformed frame still buffered is ignored, not logged as a fault."""
    store = InMemorySyncStore()
    stream = _StallingStream()
    session = SyncSession(store, device_id=MAC, send_timeout=0.05)
    task = await _attach(session, stream)
    stream.stalled = True
    # The pong stalls and drops the session; the malformed frame is already buffered.
    stream.push({"type": "ping", "t": 1})
    stream._inbound.put_nowait(b"{not json")

    with caplog.at_level("DEBUG", logger="orchestrator.sync_engine"):
        await asyncio.wait_for(task, 2)

    assert stream.attempts == 1
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "WARNING")]


async def test_a_push_of_huge_junk_ids_still_gets_one_ack_within_the_frame() -> None:
    """Rejected results cap the echoed id and reason, so junk cannot overflow the ack.

    A rejected change's reason quotes the raw value, so without caps about 4 MiB of
    junk ids would make an ack over the frame ceiling, the write would fail, and the
    valid change in the same push would go unacknowledged.
    """
    from orchestrator.sync import MAX_SYNC_FRAME

    store = InMemorySyncStore()
    session = _session(store)
    stream = FakeSyncStream()
    junk = [dict(_message(), id=f"{n:04d}" + "j" * 8000) for n in range(999)]
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [*junk, _message(updated_at=1300)]})

    await _serve(session, stream)

    acks = stream.of_type("push_ack")
    assert len(acks) == 1
    assert all(size <= MAX_SYNC_FRAME for size in stream.sizes)
    results = acks[0]["results"]
    assert len(results) == 1000
    assert all(r["status"] == "rejected" for r in results[:-1])
    assert all(len(r["id"]) <= 128 and len(r["reason"]) <= 256 for r in results[:-1])
    assert results[-1] == {"id": MESSAGE_ID, "status": "applied", "seq": 1}


def test_an_ack_over_budget_without_winners_clips_its_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The final guard: results that alone would overflow the ack are clipped.

    The codec keeps every accepted id short, so only a result built some other way
    reaches this; the guard still bounds the frame rather than trusting that.
    """
    from orchestrator import sync_engine

    monkeypatch.setattr(sync_engine, "BATCH_BYTE_BUDGET", 4096)
    results = [{"id": f"{n}" + "i" * 1500, "status": "applied", "seq": n + 1} for n in range(3)]

    fitted = sync_engine._ack_results(results)

    assert [r["seq"] for r in fitted] == [1, 2, 3]
    assert all(len(r["id"]) <= 128 for r in fitted)
    assert len(json.dumps(fitted)) <= 4096


async def test_omitted_winners_are_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One summary warning names how many winners were left out and the first one."""
    monkeypatch.setattr("orchestrator.sync_engine.BATCH_BYTE_BUDGET", 4096)
    store, ids = _store_with_big_winners(6, 1500)
    session = _session(store)
    stream = FakeSyncStream()
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 0})
    stream.push({"type": "push", "changes": [_stale_push(i) for i in ids]})

    with caplog.at_level("WARNING", logger="orchestrator.sync_engine"):
        await _serve(session, stream)

    results = stream.of_type("push_ack")[0]["results"]
    omitted = [r["id"] for r in results if "winner" not in r]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert f"omitted {len(omitted)} winners" in warnings[0]
    assert omitted[0] in warnings[0]


class _BreakingStream(FakeSyncStream):
    """A live stream whose next read fails the way a cut or reset transport does."""

    def __init__(self, error: Exception) -> None:
        """Arm the read error."""
        super().__init__()
        self.error = error
        self.broken = False
        self.aborted = False

    async def recv_frame(self) -> bytes | None:
        """Fail once broken, otherwise read normally."""
        payload = await super().recv_frame()
        if self.broken:
            raise self.error
        return payload

    def abort(self) -> None:
        """Record the abort."""
        self.aborted = True
        super().abort()


@pytest.mark.parametrize(
    "error",
    [asyncio.IncompleteReadError(b"{", 100), ConnectionResetError("Connection reset by peer")],
)
async def test_a_stream_that_breaks_ends_quietly(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    """A transport cut mid-frame or reset is a lost peer, not an internal fault."""
    store = InMemorySyncStore()
    hub = SyncHub(store)
    stream = _BreakingStream(error)
    session = SyncSession(store, device_id=MAC, hub=hub)
    task = await _attach(session, stream)

    with caplog.at_level("DEBUG", logger="orchestrator.sync_engine"):
        stream.broken = True
        stream.push({"type": "ping", "t": 1})
        await asyncio.wait_for(task, 5)

    assert stream.aborted
    assert stream.of_type("error") == []
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert hub.sessions == ()


def test_aclose_returns_when_a_write_finished_before_its_callback_ran() -> None:
    """A gather over futures that are all done completes without yielding to the loop,
    so aclose must not rely on the writes' done callbacks to empty its set: it would
    spin forever. Run on its own thread so a regression fails here instead of hanging."""

    async def scenario() -> None:
        hub = SyncHub(InMemorySyncStore())
        write = asyncio.get_running_loop().create_future()
        hub.track(write)
        write.set_result(None)  # done; its discard callback is only scheduled
        await hub.aclose()

    finished = threading.Event()

    def run() -> None:
        asyncio.run(scenario())
        finished.set()

    threading.Thread(target=run, daemon=True).start()
    assert finished.wait(5), "SyncHub.aclose spun on a finished write"
