# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Schema and retention-model tests for the canonical memory store (issue #62).

These cover the embedding-agnostic half of ``docs/specs/memory.md``: the record
schema (section 1), the scope coupling and no-leakage candidate filter (section
2.1 to 2.2), and the retention model (section 3). Embedding, the vector index,
and similarity ``retrieve`` land in issue #80 and are not exercised here.
"""

from __future__ import annotations

import pytest

from orchestrator.memory import (
    EMBEDDING_DIM,
    MAX_CONTENT_CHARS,
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
    MemorySource,
    MemoryStore,
    MemoryValidationError,
    RetentionConfig,
    scope_candidates,
    validate_content,
    validate_scope_coupling,
)

DAY = 86_400.0


# --- Record schema (spec section 1) -----------------------------------------


def test_embedding_dim_is_locked_at_768() -> None:
    """The canonical embedding dimension is fixed at 768 (spec section 4)."""
    assert EMBEDDING_DIM == 768


def test_scope_and_source_enum_values() -> None:
    """Enum string values match the wire contract (spec sections 1.1, 2.1)."""
    assert [s.value for s in MemoryScope] == ["global", "project"]
    assert {s.value for s in MemorySource} == {"user", "assistant", "import"}


def test_memory_defaults() -> None:
    """A fresh memory carries an id, timestamps, and zeroed usage counters."""
    memory = Memory(content="Prefers metric units.", scope=MemoryScope.GLOBAL)
    assert memory.id
    assert memory.source is MemorySource.USER
    assert memory.project_id is None
    assert memory.embedding_model == ""
    assert memory.created_at > 0
    assert memory.updated_at > 0
    assert memory.last_used_at is None
    assert memory.use_count == 0
    assert memory.pinned is False


# --- Scope coupling and validation (spec section 1.1) -----------------------


def test_global_memory_must_not_carry_a_project() -> None:
    """scope=global with a project_id is rejected at the store boundary."""
    with pytest.raises(MemoryValidationError) as exc:
        validate_scope_coupling(MemoryScope.GLOBAL, "proj-1")
    assert exc.value.code == "scope_project_coupled"


def test_project_memory_requires_a_project() -> None:
    """scope=project with a null project_id is rejected."""
    with pytest.raises(MemoryValidationError) as exc:
        validate_scope_coupling(MemoryScope.PROJECT, None)
    assert exc.value.code == "scope_project_coupled"


def test_valid_couplings_pass() -> None:
    """The two valid (scope, project_id) shapes validate cleanly."""
    validate_scope_coupling(MemoryScope.GLOBAL, None)
    validate_scope_coupling(MemoryScope.PROJECT, "proj-1")


def test_content_length_bounds() -> None:
    """Content must be 1 to 2000 chars; empty and oversized are rejected."""
    validate_content("x")
    validate_content("y" * MAX_CONTENT_CHARS)
    with pytest.raises(MemoryValidationError) as empty:
        validate_content("")
    assert empty.value.code == "content_empty"
    with pytest.raises(MemoryValidationError) as long:
        validate_content("z" * (MAX_CONTENT_CHARS + 1))
    assert long.value.code == "content_too_long"


# --- Scope candidate filter (spec section 2.2, the no-leakage boundary) ------


def _seed_scope_fixture() -> list[Memory]:
    return [
        Memory(content="global fact", scope=MemoryScope.GLOBAL),
        Memory(content="A fact", scope=MemoryScope.PROJECT, project_id="A"),
        Memory(content="B fact", scope=MemoryScope.PROJECT, project_id="B"),
    ]


def test_project_chat_sees_global_and_own_project_only() -> None:
    """A chat in project A gets global + A memories, never B (spec 2.2)."""
    rows = _seed_scope_fixture()
    contents = {m.content for m in scope_candidates(rows, project_id="A")}
    assert contents == {"global fact", "A fact"}


def test_no_project_chat_sees_global_only() -> None:
    """A no-project chat gets global memories only, never any project row."""
    rows = _seed_scope_fixture()
    contents = {m.content for m in scope_candidates(rows, project_id=None)}
    assert contents == {"global fact"}


def test_candidate_filter_excludes_foreign_project_at_every_position() -> None:
    """A foreign-project row is excluded regardless of list order (pre-filter)."""
    rows = list(reversed(_seed_scope_fixture()))
    for m in scope_candidates(rows, project_id="A"):
        assert m.project_id != "B"


# --- Store CRUD (spec section 6) --------------------------------------------


def test_store_is_a_memory_store() -> None:
    """The in-memory double satisfies the MemoryStore contract."""
    assert isinstance(InMemoryMemoryStore(), MemoryStore)


def test_add_get_round_trip() -> None:
    """A stored memory reads back equal by id."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="hello", scope=MemoryScope.GLOBAL))
    assert store.get_memory(stored.id) == stored


def test_add_rejects_bad_coupling() -> None:
    """add_memory enforces the scope/project coupling."""
    store = InMemoryMemoryStore()
    with pytest.raises(MemoryValidationError):
        store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL, project_id="A"))


def test_add_rejects_bad_content() -> None:
    """add_memory enforces the content length bounds."""
    store = InMemoryMemoryStore()
    with pytest.raises(MemoryValidationError):
        store.add_memory(Memory(content="", scope=MemoryScope.GLOBAL))


def test_get_unknown_returns_none() -> None:
    """An unknown id returns None, never raises."""
    assert InMemoryMemoryStore().get_memory("nope") is None


def test_list_memories_scoped() -> None:
    """Listing filters by scope and project without similarity ranking."""
    store = InMemoryMemoryStore()
    g = store.add_memory(Memory(content="g", scope=MemoryScope.GLOBAL))
    a = store.add_memory(Memory(content="a", scope=MemoryScope.PROJECT, project_id="A"))
    store.add_memory(Memory(content="b", scope=MemoryScope.PROJECT, project_id="B"))

    all_ids = {m.id for m in store.list_memories()}
    assert all_ids == {g.id, a.id} | {m.id for m in store.list_memories(scope=MemoryScope.PROJECT)}

    global_ids = {m.id for m in store.list_memories(scope=MemoryScope.GLOBAL)}
    assert global_ids == {g.id}

    project_a = {m.id for m in store.list_memories(project_id="A")}
    assert project_a == {a.id}


def test_update_content_bumps_updated_at_and_marks_stale() -> None:
    """Editing content re-times the row and marks its embedding stale (spec 1.1)."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(
        Memory(
            content="old",
            scope=MemoryScope.GLOBAL,
            embedding_model="embeddinggemma:300m@1",
            updated_at=1000.0,
        )
    )
    updated = store.update_memory(stored.id, content="new")
    assert updated.content == "new"
    assert updated.updated_at > 1000.0
    assert updated.embedding_model == ""  # stale, awaits re-embed in #80


def test_update_enforces_coupling() -> None:
    """An update that would violate coupling is rejected and does not persist."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    with pytest.raises(MemoryValidationError):
        store.update_memory(stored.id, scope=MemoryScope.PROJECT)
    assert store.get_memory(stored.id).scope is MemoryScope.GLOBAL


def test_update_project_to_global_clears_project() -> None:
    """Flipping a project memory to global drops its project_id (spec 1.1).

    This exercises the load-bearing coupling branch: a global flip must clear the
    now-invalid project_id rather than fail coupling for the wrong reason.
    """
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.PROJECT, project_id="A"))
    updated = store.update_memory(stored.id, scope=MemoryScope.GLOBAL)
    assert updated.scope is MemoryScope.GLOBAL
    assert updated.project_id is None


def test_update_global_to_project_sets_project() -> None:
    """Flipping a global memory into a project sets scope and project together."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    updated = store.update_memory(stored.id, scope=MemoryScope.PROJECT, project_id="B")
    assert updated.scope is MemoryScope.PROJECT
    assert updated.project_id == "B"


def test_update_reparents_project_memory() -> None:
    """Moving a project memory to another project keeps it a valid project row."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.PROJECT, project_id="A"))
    updated = store.update_memory(stored.id, project_id="B")
    assert updated.scope is MemoryScope.PROJECT
    assert updated.project_id == "B"


def test_update_global_flip_rejects_redundant_project_id() -> None:
    """A global flip that also echoes a project_id is rejected (strict spec 1.1).

    ``scope=global`` with a non-null ``project_id`` is an invalid pair, so the
    store rejects it rather than silently clearing the project. Callers flip to
    global by sending scope alone; the branch that clears the project only fires
    when project_id is omitted.
    """
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.PROJECT, project_id="A"))
    with pytest.raises(MemoryValidationError) as exc:
        store.update_memory(stored.id, scope=MemoryScope.GLOBAL, project_id="A")
    assert exc.value.code == "scope_project_coupled"
    # Rejected edits do not partially persist.
    assert store.get_memory(stored.id).scope is MemoryScope.PROJECT


def test_update_unknown_raises_key_error() -> None:
    """Updating a missing memory raises KeyError."""
    with pytest.raises(KeyError, match="unknown memory: ghost"):
        InMemoryMemoryStore().update_memory("ghost", pinned=True)


def test_delete_is_hard() -> None:
    """User delete removes the row entirely and immediately (spec 3.6)."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    store.delete_memory(stored.id)
    assert store.get_memory(stored.id) is None
    assert store.list_memories() == []


def test_mark_used_increments_usage() -> None:
    """Marking a row used records last_used_at and bumps use_count (spec 6)."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    store.mark_used([stored.id], now=5000.0)
    row = store.get_memory(stored.id)
    assert row.use_count == 1
    assert row.last_used_at == 5000.0


# --- Retention model (spec section 3) ---------------------------------------


def test_pinned_rows_never_expire() -> None:
    """A pinned, ancient, never-used row survives the sweep (spec 3.1)."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(
        Memory(content="keep", scope=MemoryScope.GLOBAL, pinned=True, created_at=0.0)
    )
    report = store.sweep_retention(now=1000 * DAY)
    assert report.soft_deleted == 0
    assert store.get_memory(stored.id) is not None


def test_never_used_idle_row_is_soft_deleted() -> None:
    """A never-used row past the idle threshold is soft-deleted (spec 3.2)."""
    store = InMemoryMemoryStore()
    config = RetentionConfig(retention_idle_days=365.0)
    stored = store.add_memory(Memory(content="stale", scope=MemoryScope.GLOBAL, created_at=0.0))
    report = store.sweep_retention(now=400 * DAY, config=config)
    assert report.soft_deleted == 1
    # Soft-deleted rows disappear from management reads and similarity retrieval.
    assert store.get_memory(stored.id) is None


def test_recently_created_row_survives() -> None:
    """A young never-used row is kept (below the idle threshold)."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(
        Memory(content="fresh", scope=MemoryScope.GLOBAL, created_at=399 * DAY)
    )
    report = store.sweep_retention(now=400 * DAY)
    assert report.soft_deleted == 0
    assert store.get_memory(stored.id) is not None


def test_used_then_idle_row_expires_on_longer_threshold() -> None:
    """A used row expires only after the longer used-then-idle window (spec 3.3)."""
    store = InMemoryMemoryStore()
    config = RetentionConfig(retention_unused_days=730.0)
    stored = store.add_memory(
        Memory(
            content="was useful once",
            scope=MemoryScope.GLOBAL,
            created_at=0.0,
            last_used_at=10 * DAY,
            use_count=3,
        )
    )
    # Just after last_used_at it survives; past 730 days it expires.
    assert store.sweep_retention(now=700 * DAY, config=config).soft_deleted == 0
    assert store.get_memory(stored.id) is not None
    assert store.sweep_retention(now=800 * DAY, config=config).soft_deleted == 1
    assert store.get_memory(stored.id) is None


def test_tombstoned_rows_hard_delete_after_grace() -> None:
    """A soft-deleted row is purged once past the grace window (spec 3.4)."""
    store = InMemoryMemoryStore()
    config = RetentionConfig(retention_idle_days=365.0, purge_grace_days=30.0)
    store.add_memory(Memory(content="stale", scope=MemoryScope.GLOBAL, created_at=0.0))

    first = store.sweep_retention(now=400 * DAY, config=config)
    assert first.soft_deleted == 1 and first.hard_deleted == 0

    # Within grace: still tombstoned, not yet purged.
    mid = store.sweep_retention(now=420 * DAY, config=config)
    assert mid.hard_deleted == 0
    # Past grace: hard-deleted.
    late = store.sweep_retention(now=440 * DAY, config=config)
    assert late.hard_deleted == 1


def test_sweep_is_idempotent_at_a_fixed_now() -> None:
    """Running the sweep twice at the same instant is a no-op the second time."""
    store = InMemoryMemoryStore()
    config = RetentionConfig(retention_idle_days=365.0)
    store.add_memory(Memory(content="stale", scope=MemoryScope.GLOBAL, created_at=0.0))
    store.add_memory(Memory(content="fresh", scope=MemoryScope.GLOBAL, created_at=399 * DAY))

    first = store.sweep_retention(now=400 * DAY, config=config)
    second = store.sweep_retention(now=400 * DAY, config=config)
    assert first.soft_deleted == 1
    assert second.soft_deleted == 0
    assert second.hard_deleted == 0
    assert second.cap_evicted == 0


def test_cap_evicts_lowest_value_rows_first() -> None:
    """Over the per-scope cap, the lowest-value non-pinned rows are evicted (spec 3.5)."""
    store = InMemoryMemoryStore()
    config = RetentionConfig(max_rows_per_scope=2)
    keep_pinned = store.add_memory(
        Memory(content="pinned", scope=MemoryScope.GLOBAL, pinned=True, created_at=500 * DAY)
    )
    keep_used = store.add_memory(
        Memory(
            content="popular",
            scope=MemoryScope.GLOBAL,
            created_at=500 * DAY,
            last_used_at=500 * DAY,
            use_count=9,
        )
    )
    evict = store.add_memory(
        Memory(content="lonely", scope=MemoryScope.GLOBAL, created_at=500 * DAY, use_count=0)
    )

    report = store.sweep_retention(now=510 * DAY, config=config)
    assert report.cap_evicted == 1
    assert store.get_memory(evict.id) is None
    assert store.get_memory(keep_pinned.id) is not None
    assert store.get_memory(keep_used.id) is not None


def test_cap_is_per_scope_not_global() -> None:
    """Each project and the global scope are capped independently (spec 3.5)."""
    store = InMemoryMemoryStore()
    config = RetentionConfig(max_rows_per_scope=1)
    store.add_memory(Memory(content="g1", scope=MemoryScope.GLOBAL, created_at=500 * DAY))
    store.add_memory(Memory(content="g2", scope=MemoryScope.GLOBAL, created_at=500 * DAY))
    store.add_memory(
        Memory(content="a1", scope=MemoryScope.PROJECT, project_id="A", created_at=500 * DAY)
    )

    report = store.sweep_retention(now=510 * DAY, config=config)
    # One global row evicted to reach the cap of 1; project A already at the cap.
    assert report.cap_evicted == 1
    assert len(store.list_memories(scope=MemoryScope.GLOBAL)) == 1
    assert len(store.list_memories(project_id="A")) == 1
    assert report.per_scope["global"].cap_evicted == 1
    # Project A stayed at the cap, so it is not reported as touched this sweep.
    assert "project:A" not in report.per_scope
