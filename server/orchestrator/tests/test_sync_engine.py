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
        self.closed = False

    @property
    def peer_device_id(self) -> str:
        """The verified peer identity the sidecar delivered at attach time."""
        return self._peer_device_id

    async def send_frame(self, payload: bytes) -> None:
        """Record one outbound frame body."""
        self.sent.append(json.loads(payload))

    async def recv_frame(self) -> bytes | None:
        """Return the next queued inbound frame, or None at end of stream."""
        return await self._inbound.get()

    async def aclose(self) -> None:
        """Mark the stream closed."""
        self.closed = True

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
    stream.push({"type": "hello", "protocol_version": 1, "device_id": PHONE, "cursor": 2})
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
    hub = SyncHub(store, device_id=MAC)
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
    hub = SyncHub(store, device_id=MAC)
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
    hub = SyncHub(store, device_id=MAC)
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
