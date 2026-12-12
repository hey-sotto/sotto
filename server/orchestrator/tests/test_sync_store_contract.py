# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The shared SyncStore contract suite (docs/specs/sync.md section 12).

One parametrized module encodes the canonical store obligations once and runs
them against every backend: the in-memory double, the SQLite ``SqlSyncStore``,
and, when ``SOTTO_TEST_PG_URL`` is set, the Postgres ``SqlSyncStore``. This is
the same "one contract test, both impls" arrangement the ChatStore and
MemoryStore contracts already use; the Postgres parameter is marked so a local
``uv run pytest`` runs only the memory and SQLite legs.

The obligations under test are spec section 12's list: ``apply_change`` under the
LWW rule with monotonic ``seq``, ``changes_since`` ordering and cap, ``head``,
``epoch``, tombstones with explicit cascade (section 9.1), the 90-day GC horizon
(section 9.2), and rejection of a malformed ``tool_toggle`` id encoding.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from orchestrator.db import to_sync_url
from orchestrator.sync import Change, tool_toggle_id
from orchestrator.sync_store import (
    MAX_PULL_LIMIT,
    TOMBSTONE_HORIZON_MS,
    InMemorySyncStore,
    SyncStore,
    build_sync_store,
)

PROJECT_ID = "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f"
CHAT_ID = "0190d3a0-1111-7000-8000-000000000001"
OTHER_CHAT_ID = "0190d3a0-1111-7000-8000-000000000009"
MESSAGE_ID = "0190d3a0-2222-7000-8000-000000000002"
MEMORY_ID = "0190d3a0-3333-7000-8000-000000000003"
PHONE = "aa" * 32
MAC = "bb" * 32


@dataclass(slots=True)
class _Factory:
    """A reusable way to open a fresh or reopened store of one backend.

    Arguments:
        open: Callable returning a SyncStore pointed at the same target. Calling
            it twice against a durable backend reopens the same database.
        durable: Whether the backend persists across reopen.
    """

    open: Callable[[], SyncStore]
    durable: bool


def _require_pg_url() -> str:
    """Return ``SOTTO_TEST_PG_URL`` or skip the test when it is unset."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres contract leg is CI-only")
    return pg_url


def _reset_postgres(sync_url: str) -> None:
    """Drop any schema a prior test left so each test starts from an empty store."""
    from alembic import command

    from migration_helpers import make_alembic_config

    config = make_alembic_config(sync_url)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = sync_url
    try:
        command.downgrade(config, "base")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous


@pytest.fixture(params=["memory", "sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def factory(request: pytest.FixtureRequest, tmp_path) -> Iterator[_Factory]:
    """Yield a backend factory for the parametrized sync store under test."""
    if request.param == "memory":
        store = InMemorySyncStore()
        yield _Factory(open=lambda: store, durable=False)
        return

    if request.param == "sqlite":
        db_url = f"sqlite+pysqlite:///{tmp_path / 'sync.db'}"
        yield _Factory(open=lambda: build_sync_store(db_url), durable=True)
        return

    pg_url = _require_pg_url()
    _reset_postgres(to_sync_url(pg_url))
    yield _Factory(open=lambda: build_sync_store(pg_url), durable=True)


@pytest.fixture
def store(factory: _Factory) -> SyncStore:
    """Open a fresh store from the parametrized factory."""
    return factory.open()


def _project(updated_at: int = 1000, by: str = MAC) -> Change:
    """A project upsert."""
    return Change(
        entity="project",
        id=PROJECT_ID,
        op="upsert",
        updated_at=updated_at,
        updated_by=by,
        fields={
            "name": "Work",
            "instructions": "Be terse.",
            "tool_overrides": {"send_sms": True},
            "created_at": 1000,
        },
    )


def _chat(
    chat_id: str = CHAT_ID, project_id: str | None = PROJECT_ID, updated_at: int = 1100
) -> Change:
    """A chat upsert, optionally inside a project."""
    return Change(
        entity="chat",
        id=chat_id,
        op="upsert",
        updated_at=updated_at,
        updated_by=MAC,
        fields={"project_id": project_id, "title": "Planning", "created_at": 1100},
    )


def _message(
    message_id: str = MESSAGE_ID,
    chat_id: str = CHAT_ID,
    updated_at: int = 1200,
    by: str = MAC,
    content: str = "hello",
) -> Change:
    """A message upsert inside a chat."""
    return Change(
        entity="message",
        id=message_id,
        op="upsert",
        updated_at=updated_at,
        updated_by=by,
        fields={
            "chat_id": chat_id,
            "role": "assistant",
            "content": content,
            "created_at": 1200,
            "tool_calls": None,
            "tool_call_id": None,
        },
    )


def _toggle(scope: str = "global", tool: str = "send_sms", updated_at: int = 1300) -> Change:
    """A tool toggle upsert with the deterministic id encoding."""
    return Change(
        entity="tool_toggle",
        id=tool_toggle_id(scope, tool),
        op="upsert",
        updated_at=updated_at,
        updated_by=MAC,
        fields={"tool_id": tool, "scope": scope, "enabled": True, "confirm": "default"},
    )


def _memory(scope: str = "global", updated_at: int = 1400) -> Change:
    """A memory upsert at global or project scope."""
    return Change(
        entity="memory",
        id=MEMORY_ID,
        op="upsert",
        updated_at=updated_at,
        updated_by=MAC,
        fields={"scope": scope, "content": "Prefers metric units.", "created_at": 1400},
    )


def _delete(change: Change, updated_at: int, by: str = PHONE) -> Change:
    """A delete for the same entity and id as `change`."""
    return Change(
        entity=change.entity, id=change.id, op="delete", updated_at=updated_at, updated_by=by
    )


def test_apply_assigns_a_seq_and_is_readable_back(store: SyncStore) -> None:
    """An accepted change is applied, sequenced, and returned by changes_since."""
    result = store.apply_change(_project())
    assert result.status == "applied"
    assert result.seq == 1
    assert store.head() == 1

    changes = store.changes_since(0)
    assert [c.id for c in changes] == [PROJECT_ID]
    assert changes[0].seq == 1
    assert changes[0].fields is not None
    assert changes[0].fields["name"] == "Work"


def test_seq_is_strictly_monotonic_and_never_reused(store: SyncStore) -> None:
    """Obligation: seq is strictly monotonic and never reused within an epoch."""
    seqs = [
        store.apply_change(_project()).seq,
        store.apply_change(_chat()).seq,
        store.apply_change(_message()).seq,
        # A second write to an existing id takes a new seq, never the old one.
        store.apply_change(_message(updated_at=1201, content="edited")).seq,
    ]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)
    assert store.head() == seqs[-1]

    # The compacted log carries the row once, at its newest seq.
    messages = [c for c in store.changes_since(0) if c.entity == "message"]
    assert len(messages) == 1
    assert messages[0].seq == seqs[-1]
    assert messages[0].fields is not None
    assert messages[0].fields["content"] == "edited"


def test_a_losing_change_is_dropped_and_returns_the_winner(store: SyncStore) -> None:
    """A stale change is not applied, takes no seq, and comes back with the winner."""
    store.apply_change(_message(updated_at=1200, content="newer"))
    head_before = store.head()

    result = store.apply_change(_message(updated_at=1100, content="older"))
    assert result.status == "stale"
    assert result.seq is None
    assert result.winner is not None
    assert result.winner.fields is not None
    assert result.winner.fields["content"] == "newer"
    assert result.winner.seq == head_before
    assert store.head() == head_before


def test_reapplying_the_same_change_is_a_no_op(store: SyncStore) -> None:
    """Idempotence: the identical change re-applied is stale, not a second write."""
    change = _message()
    first = store.apply_change(change)
    second = store.apply_change(change)
    assert first.status == "applied"
    assert second.status == "stale"
    assert store.head() == first.seq


def test_lww_is_order_independent(store: SyncStore) -> None:
    """Applying A then B yields the same stored state as B then A (section 12)."""
    second_id = "0190d3a0-2222-7000-8000-00000000000f"

    store.apply_change(_message(updated_at=1200, by=MAC, content="older"))
    store.apply_change(_message(updated_at=1300, by=PHONE, content="newer"))
    forward = store.get(MESSAGE_ID)

    # The same pair in the opposite order, under a second id so both runs live in
    # one store (a durable factory reopens the same database).
    store.apply_change(_message(message_id=second_id, updated_at=1300, by=PHONE, content="newer"))
    store.apply_change(_message(message_id=second_id, updated_at=1200, by=MAC, content="older"))
    reverse = store.get(second_id)

    assert forward is not None and reverse is not None
    assert forward.fields is not None and reverse.fields is not None
    assert forward.fields["content"] == reverse.fields["content"] == "newer"
    assert forward.updated_by == reverse.updated_by == PHONE


def test_a_child_with_a_missing_parent_is_accepted(store: SyncStore) -> None:
    """Section 7.6: a dangling child is stored, never rejected."""
    result = store.apply_change(_message())
    assert result.status == "applied"
    assert store.get(MESSAGE_ID) is not None


def test_delete_leaves_a_tombstone_with_a_higher_seq(store: SyncStore) -> None:
    """Obligation: a delete tombstone takes a seq above the row's last seq."""
    applied = store.apply_change(_message())
    tomb = store.apply_change(_delete(_message(), updated_at=1300))
    assert tomb.status == "applied"
    assert tomb.seq is not None and applied.seq is not None
    assert tomb.seq > applied.seq

    stored = store.get(MESSAGE_ID)
    assert stored is not None
    assert stored.is_delete
    assert stored.fields is None
    # Tombstones replicate exactly like upserts (section 9).
    replicated = [c for c in store.changes_since(0) if c.id == MESSAGE_ID]
    assert len(replicated) == 1
    assert replicated[0].is_delete


def test_deleting_a_project_cascades_explicitly_on_the_wire(store: SyncStore) -> None:
    """Section 9.1: a project delete emits tombstones for everything it owns."""
    store.apply_change(_project())
    store.apply_change(_chat())
    store.apply_change(_message())
    store.apply_change(_toggle(scope=PROJECT_ID, tool="calendar_write"))
    store.apply_change(_memory(scope=PROJECT_ID))
    # A chat outside the project must survive the cascade.
    store.apply_change(_chat(chat_id=OTHER_CHAT_ID, project_id=None))

    result = store.apply_change(_delete(_project(), updated_at=1500))
    assert result.status == "applied"

    cascaded = {c.id: c for c in result.cascade}
    assert set(cascaded) == {
        CHAT_ID,
        MESSAGE_ID,
        tool_toggle_id(PROJECT_ID, "calendar_write"),
        MEMORY_ID,
    }
    for change in cascaded.values():
        assert change.is_delete
        # Same clock and requesting device as the triggering delete (section 9.1).
        assert change.updated_at == 1500
        assert change.updated_by == PHONE
        assert change.seq is not None and change.seq > result.seq

    surviving = store.get(OTHER_CHAT_ID)
    assert surviving is not None and not surviving.is_delete


def test_deleting_a_chat_cascades_to_its_messages(store: SyncStore) -> None:
    """Section 9.1: a chat delete emits tombstones for that chat's messages."""
    store.apply_change(_chat())
    store.apply_change(_message())
    result = store.apply_change(_delete(_chat(), updated_at=1500))
    assert [c.id for c in result.cascade] == [MESSAGE_ID]
    stored = store.get(MESSAGE_ID)
    assert stored is not None and stored.is_delete


def test_a_cascade_loses_to_a_newer_child_edit(store: SyncStore) -> None:
    """A cascade tombstone is resolved by the normal LWW rule (section 9.1)."""
    store.apply_change(_chat())
    store.apply_change(_message(updated_at=2000, content="edited elsewhere"))

    result = store.apply_change(_delete(_chat(), updated_at=1500))
    assert result.status == "applied"
    assert result.cascade == []
    survivor = store.get(MESSAGE_ID)
    assert survivor is not None and not survivor.is_delete


def test_tool_toggle_id_encoding_mismatch_is_rejected(store: SyncStore) -> None:
    """Obligation: a mismatched toggle id is rejected, never silently divergent."""
    bad = _toggle()
    bad.id = "tool:global:place_call"
    result = store.apply_change(bad)
    assert result.status == "rejected"
    assert result.reason is not None and "id" in result.reason
    assert store.head() == 0
    assert store.get(bad.id) is None


def test_changes_since_filters_by_entity(store: SyncStore) -> None:
    """An entity filter reads only that entity's records, still ascending by seq."""
    store.apply_change(_project())
    store.apply_change(_toggle(tool="send_sms"))
    store.apply_change(_chat())
    store.apply_change(_toggle(tool="get_battery"))
    store.apply_change(_message())

    toggles = store.changes_since(0, entity="tool_toggle")

    assert [(c.entity, c.seq) for c in toggles] == [("tool_toggle", 2), ("tool_toggle", 4)]
    assert [c.seq for c in store.changes_since(2, entity="tool_toggle")] == [4]
    assert [c.seq for c in store.changes_since(0, 1, entity="tool_toggle")] == [2]


def test_changes_since_is_ascending_and_capped(store: SyncStore) -> None:
    """pull ordering: ascending by seq, above the cursor, capped at 1000."""
    store.apply_change(_project())
    store.apply_change(_chat())
    store.apply_change(_message())

    everything = store.changes_since(0)
    assert [c.seq for c in everything] == [1, 2, 3]

    assert [c.seq for c in store.changes_since(1)] == [2, 3]
    assert [c.seq for c in store.changes_since(3)] == []
    assert len(store.changes_since(0, limit=2)) == 2
    # An over-large limit is capped rather than honored (section 5.3).
    assert len(store.changes_since(0, limit=MAX_PULL_LIMIT * 10)) == 3


def test_epoch_is_a_stable_uuid_across_reopen(store: SyncStore, factory: _Factory) -> None:
    """Section 8: the epoch is minted once and survives a reopen."""
    epoch = store.epoch()
    assert len(epoch) == 36
    assert store.epoch() == epoch
    if factory.durable:
        assert factory.open().epoch() == epoch


def test_bump_epoch_regenerates_a_fresh_uuid(store: SyncStore, factory: _Factory) -> None:
    """Section 8 / issue #312: bump_epoch mints a new epoch and persists it."""
    before = store.epoch()
    after = store.bump_epoch()

    assert after != before
    assert len(after) == 36
    # The store reports the new epoch, and a durable backend keeps it across reopen,
    # so the phone forces full_resync against the regenerated epoch.
    assert store.epoch() == after
    if factory.durable:
        assert factory.open().epoch() == after


def test_bump_epoch_preserves_the_change_log(store: SyncStore) -> None:
    """Bumping the epoch does not rewind the log: only the epoch changes."""
    store.apply_change(_project())
    store.apply_change(_chat())

    store.bump_epoch()

    assert store.head() == 2
    assert [c.id for c in store.changes_since(0)] == [PROJECT_ID, CHAT_ID]


def test_close_releases_the_store_without_error(store: SyncStore) -> None:
    """Issue #312: close() releases the backing resources and never raises."""
    store.apply_change(_project())
    store.close()  # a disposed engine (or the in-memory no-op) must not raise


def test_state_survives_reopen(store: SyncStore, factory: _Factory) -> None:
    """A durable backend keeps its log, head, and epoch across a reopen."""
    if not factory.durable:
        pytest.skip("the in-memory backend is not durable by construction")
    store.apply_change(_project())
    store.apply_change(_chat())

    reopened = factory.open()
    assert reopened.head() == 2
    assert [c.id for c in reopened.changes_since(0)] == [PROJECT_ID, CHAT_ID]


def test_tombstones_older_than_the_horizon_are_collected(store: SyncStore) -> None:
    """Section 9.2: a tombstone past the 90-day horizon is GC'd and watermarked."""
    store.apply_change(_message())
    tomb = store.apply_change(_delete(_message(), updated_at=1_000_000))
    live = store.apply_change(_chat())

    now = 1_000_000 + TOMBSTONE_HORIZON_MS + 1
    collected = store.gc_tombstones(now_ms=now)
    assert collected == 1
    assert store.get(MESSAGE_ID) is None
    assert [c.id for c in store.changes_since(0)] == [CHAT_ID]

    # The watermark records that a delete below this seq is no longer replayable,
    # which is what makes a stale phone's cursor unresumable (section 9.2).
    assert tomb.seq is not None and live.seq is not None
    assert store.gc_watermark() == tomb.seq
    assert store.head() == live.seq


def test_gc_keeps_tombstones_inside_the_horizon(store: SyncStore) -> None:
    """A tombstone younger than the horizon is retained and still replicates."""
    store.apply_change(_message())
    store.apply_change(_delete(_message(), updated_at=1_000_000))

    assert store.gc_tombstones(now_ms=1_000_000 + TOMBSTONE_HORIZON_MS - 1) == 0
    assert store.gc_watermark() == 0
    stored = store.get(MESSAGE_ID)
    assert stored is not None and stored.is_delete


def test_gc_can_collect_the_row_holding_the_highest_seq(store: SyncStore) -> None:
    """A tombstone stamped long ago can hold the newest seq, and GC takes it.

    This is the case that decouples ``head`` (a monotonic counter) from the log's
    highest surviving seq: a phone that was offline for months pushes a delete
    stamped months ago, which is assigned the current head and is immediately
    past the horizon. Anything deriving "is there more to pull" from ``head``
    rather than from the log livelocks here.
    """
    store.apply_change(_chat())
    old_delete = store.apply_change(_delete(_message(), updated_at=1_000_000))

    collected = store.gc_tombstones(now_ms=1_000_000 + TOMBSTONE_HORIZON_MS + 1)

    assert collected == 1
    assert old_delete.seq == store.head()
    assert store.gc_watermark() == store.head()
    # The log's highest surviving seq is now below head, and nothing remains to
    # pull above the last surviving change.
    remaining = store.changes_since(0)
    assert [c.seq for c in remaining] == [1]
    assert store.changes_since(1) == []


def test_a_child_upserted_after_its_parents_tombstone_is_cascaded(store: SyncStore) -> None:
    """Order independence (section 12) extends to the cascade of section 9.1.

    Applying {project delete, then chat upsert} must land the same state as
    {chat upsert, then project delete}: in both orders the newer project delete
    beats the older chat, so the chat ends up tombstoned rather than living on
    under a deleted parent forever.
    """
    store.apply_change(_project())
    store.apply_change(_delete(_project(), updated_at=2000))

    result = store.apply_change(_chat(updated_at=100))

    assert result.status == "applied"
    assert [c.id for c in result.cascade] == [CHAT_ID]
    stored = store.get(CHAT_ID)
    assert stored is not None
    assert stored.is_delete
    assert stored.updated_at == 2000


def test_a_child_newer_than_its_parents_tombstone_survives(store: SyncStore) -> None:
    """The late child wins when its own clock beats the parent's delete (4.1)."""
    store.apply_change(_project())
    store.apply_change(_delete(_project(), updated_at=2000))

    result = store.apply_change(_chat(updated_at=3000))

    assert result.cascade == []
    stored = store.get(CHAT_ID)
    assert stored is not None and not stored.is_delete


def test_concurrent_applies_do_not_lose_changes(factory: _Factory) -> None:
    """Section 12: seq is never reused, including under concurrent writers.

    Four threads apply distinct changes at once against one durable store. Every
    apply must succeed with its own seq: a store that reads the sequence outside
    its write transaction hands the same seq to two writers, and the unique index
    then turns a silently reused seq into a lost change.
    """
    if not factory.durable:
        pytest.skip("the in-memory store is single-threaded by construction")

    import threading

    store = factory.open()
    errors: list[BaseException] = []
    seqs: list[int] = []
    lock = threading.Lock()
    start = threading.Barrier(4)

    def worker(worker_id: int) -> None:
        start.wait()
        for index in range(10):
            change = _message(
                message_id=f"0190d3a0-{worker_id:04d}-7000-8000-{index:012d}",
                updated_at=1000 + index,
            )
            try:
                result = store.apply_change(change)
            except Exception as exc:  # recorded, then asserted on in the main thread
                with lock:
                    errors.append(exc)
                return
            with lock:
                if result.seq is not None:
                    seqs.append(result.seq)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, f"concurrent apply raised: {errors[0]!r}"
    assert len(seqs) == 40
    assert len(set(seqs)) == 40, "a seq was handed out twice"
    assert len(store.changes_since(0, limit=MAX_PULL_LIMIT)) == 40


def test_heavy_concurrent_applies_never_refuse_a_change(factory: _Factory) -> None:
    """Issue 67: a writer must not lose the race for seq enough times to be refused.

    Sixteen threads apply distinct changes at once. On SQLite two writers that read
    the same seq collide on the unique index; if the store resolves that by retrying
    a bounded number of times, a burst makes some writer exhaust its retries and the
    change is refused. The write lock taken before the first read removes the race.
    """
    if not factory.durable:
        pytest.skip("the in-memory store is single-threaded by construction")

    import threading

    writers, per_writer = 16, 15
    store = factory.open()
    errors: list[BaseException] = []
    seqs: list[int] = []
    lock = threading.Lock()
    start = threading.Barrier(writers)

    def worker(worker_id: int) -> None:
        start.wait()
        for index in range(per_writer):
            change = _message(
                message_id=f"0190d3a1-{worker_id:04d}-7000-8000-{index:012d}",
                updated_at=1000 + index,
            )
            try:
                result = store.apply_change(change)
            except Exception as exc:
                with lock:
                    errors.append(exc)
                return
            with lock:
                if result.seq is not None:
                    seqs.append(result.seq)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    total = writers * per_writer
    assert not errors, f"concurrent apply raised: {errors[0]!r}"
    assert sorted(seqs) == list(range(1, total + 1)), "a seq was lost, reused or skipped"
    assert len(store.changes_since(0, limit=MAX_PULL_LIMIT)) == total
