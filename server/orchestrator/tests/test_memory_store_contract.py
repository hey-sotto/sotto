# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The shared MemoryStore contract suite (docs/specs/memory.md section 8.1).

One parametrized module encodes the durable memory contract once and runs it
against every backend: the in-memory double, the SQLite ``SqlMemoryStore``, and,
when ``SOTTO_TEST_PG_URL`` is set, the Postgres ``SqlMemoryStore``. This is the
"one contract test, both impls" rule the ChatStore already follows, extended to
memory: CRUD, scope/project coupling rejection, re-embed on content edit,
retention sweep outcomes, and retrieval ordering must be identical across
backends. The Postgres parameter is marked so a local ``uv run pytest`` runs only
the memory and SQLite legs; CI provides an ephemeral pgvector-enabled Postgres and
sets the variable, matching the ChatStore contract's arrangement.

The management CRUD and retention paths run against a plain, index-free store; the
embed/reindex/deindex and retrieval-ordering paths run against a store composed
with a shared :class:`~orchestrator.embedding.DeterministicEmbedder` and the
backend's own :class:`~orchestrator.vector_index.VectorIndex`, so a create embeds
into exactly the index a query reads and a delete pulls the vector back out.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from orchestrator.db import to_sync_url
from orchestrator.embedding import DeterministicEmbedder
from orchestrator.memory import (
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
    MemorySource,
    MemoryStore,
    MemoryValidationError,
    RetentionConfig,
)
from orchestrator.sql_memory import SqlMemoryStore, build_memory_store
from orchestrator.vector_index import InMemoryVectorIndex, VectorIndex, build_vector_index

DAY = 86_400.0


@dataclass(slots=True)
class _Factory:
    """A reusable way to open the parametrized backend, plain or indexed.

    Arguments:
        open: Open the plain, index-free store; twice against a durable backend
            reopens the same database.
        open_indexed: Open a store composed with a fresh embedder and the backend's
            own vector index, returning all three so a test can query the index.
        durable: Whether the backend persists across reopen.
    """

    open: Callable[[], MemoryStore]
    open_indexed: Callable[[], tuple[MemoryStore, VectorIndex, DeterministicEmbedder]]
    durable: bool


def _require_pg_url() -> str:
    """Return ``SOTTO_TEST_PG_URL`` or skip when it is unset."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres contract leg is CI-only")
    return pg_url


def _reset_postgres(sync_url: str) -> None:
    """Restore an empty store: downgrade the schema and drop the vector table.

    The CI Postgres persists across tests, so the "fresh, empty store"
    precondition is restored by downgrading to base (drops the ``memory`` table)
    and dropping ``memory_vec`` (which lives outside Alembic). ``build_memory_store``
    re-applies ``upgrade head`` on the next open. Dropping ``memory_vec`` also keeps
    the migration autogenerate check from ever seeing an untracked table.

    Arguments:
        sync_url: A synchronous Postgres SQLAlchemy URL.
    """
    from alembic import command
    from sqlalchemy import text

    from migration_helpers import make_alembic_config
    from orchestrator.db import make_engine

    engine = make_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS memory_vec"))
    engine.dispose()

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
    """Yield a backend factory for the parametrized store under test."""
    if request.param == "memory":
        plain = build_memory_store("memory")
        embedder = DeterministicEmbedder()
        index = InMemoryVectorIndex()
        indexed = build_memory_store("memory", embedder=embedder, index=index)
        yield _Factory(
            open=lambda: plain,
            open_indexed=lambda: (indexed, index, embedder),
            durable=False,
        )
        return

    if request.param == "sqlite":
        plain_url = f"sqlite+pysqlite:///{tmp_path / 'plain.db'}"
        indexed_url = f"sqlite+pysqlite:///{tmp_path / 'indexed.db'}"
        embedder = DeterministicEmbedder()

        def open_indexed() -> tuple[MemoryStore, VectorIndex, DeterministicEmbedder]:
            index = build_vector_index(indexed_url)
            return build_memory_store(indexed_url, embedder=embedder, index=index), index, embedder

        yield _Factory(
            open=lambda: build_memory_store(plain_url),
            open_indexed=open_indexed,
            durable=True,
        )
        return

    pg_url = _require_pg_url()
    sync_url = to_sync_url(pg_url)
    embedder = DeterministicEmbedder()
    _reset_postgres(sync_url)

    def open_indexed_pg() -> tuple[MemoryStore, VectorIndex, DeterministicEmbedder]:
        index = build_vector_index(pg_url)
        return build_memory_store(pg_url, embedder=embedder, index=index), index, embedder

    try:
        yield _Factory(
            open=lambda: build_memory_store(pg_url),
            open_indexed=open_indexed_pg,
            durable=True,
        )
    finally:
        _reset_postgres(sync_url)


@pytest.fixture
def store(factory: _Factory) -> MemoryStore:
    """Open a fresh, plain (index-free) store from the parametrized factory."""
    return factory.open()


# --- CRUD (spec section 6) --------------------------------------------------


def test_add_get_round_trip(store: MemoryStore) -> None:
    """A stored memory reads back equal by id."""
    stored = store.add_memory(
        Memory(content="Prefers metric units.", scope=MemoryScope.GLOBAL, source=MemorySource.USER)
    )
    assert store.get_memory(stored.id) == stored


def test_durable_store_survives_reopen(factory: _Factory) -> None:
    """A durable backend still holds a memory after the store is reopened."""
    if not factory.durable:
        pytest.skip("in-memory backend is not durable across reopen")
    stored = factory.open().add_memory(Memory(content="remember me", scope=MemoryScope.GLOBAL))
    assert factory.open().get_memory(stored.id) == stored


def test_add_rejects_bad_coupling(store: MemoryStore) -> None:
    """add_memory enforces the scope/project coupling at the boundary."""
    with pytest.raises(MemoryValidationError):
        store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL, project_id="A"))
    with pytest.raises(MemoryValidationError):
        store.add_memory(Memory(content="x", scope=MemoryScope.PROJECT))


def test_add_rejects_bad_content(store: MemoryStore) -> None:
    """add_memory enforces the content length bounds."""
    with pytest.raises(MemoryValidationError):
        store.add_memory(Memory(content="", scope=MemoryScope.GLOBAL))


def test_get_unknown_returns_none(store: MemoryStore) -> None:
    """An unknown id returns None, never raises."""
    assert store.get_memory("nope") is None


def test_list_memories_scoped(store: MemoryStore) -> None:
    """Listing filters by scope and project without similarity ranking."""
    g = store.add_memory(Memory(content="g", scope=MemoryScope.GLOBAL))
    a = store.add_memory(Memory(content="a", scope=MemoryScope.PROJECT, project_id="A"))
    b = store.add_memory(Memory(content="b", scope=MemoryScope.PROJECT, project_id="B"))

    assert {m.id for m in store.list_memories()} == {g.id, a.id, b.id}
    assert {m.id for m in store.list_memories(scope=MemoryScope.GLOBAL)} == {g.id}
    assert {m.id for m in store.list_memories(scope=MemoryScope.PROJECT)} == {a.id, b.id}
    assert {m.id for m in store.list_memories(project_id="A")} == {a.id}


def test_update_content_bumps_updated_at(store: MemoryStore) -> None:
    """Editing content re-times the row (spec 1.1)."""
    stored = store.add_memory(Memory(content="old", scope=MemoryScope.GLOBAL, updated_at=1000.0))
    updated = store.update_memory(stored.id, content="new")
    assert updated.content == "new"
    assert updated.updated_at > 1000.0


def test_plain_update_content_marks_embedding_stale(store: MemoryStore) -> None:
    """Without an embedder, a content edit blanks the model for a re-embed sweep."""
    stored = store.add_memory(
        Memory(
            content="old",
            scope=MemoryScope.GLOBAL,
            embedding_model="embeddinggemma:300m@1",
        )
    )
    assert store.update_memory(stored.id, content="new").embedding_model == ""


def test_update_enforces_coupling(store: MemoryStore) -> None:
    """An update that would violate coupling is rejected and does not persist."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    with pytest.raises(MemoryValidationError):
        store.update_memory(stored.id, scope=MemoryScope.PROJECT)
    assert store.get_memory(stored.id).scope is MemoryScope.GLOBAL


def test_update_project_to_global_clears_project(store: MemoryStore) -> None:
    """Flipping a project memory to global drops its project_id (spec 1.1)."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.PROJECT, project_id="A"))
    updated = store.update_memory(stored.id, scope=MemoryScope.GLOBAL)
    assert updated.scope is MemoryScope.GLOBAL
    assert updated.project_id is None


def test_update_global_to_project_sets_project(store: MemoryStore) -> None:
    """Flipping a global memory into a project sets scope and project together."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    updated = store.update_memory(stored.id, scope=MemoryScope.PROJECT, project_id="B")
    assert updated.scope is MemoryScope.PROJECT
    assert updated.project_id == "B"


def test_update_global_flip_rejects_redundant_project_id(store: MemoryStore) -> None:
    """A global flip that also echoes a project_id is rejected (strict spec 1.1)."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.PROJECT, project_id="A"))
    with pytest.raises(MemoryValidationError) as exc:
        store.update_memory(stored.id, scope=MemoryScope.GLOBAL, project_id="A")
    assert exc.value.code == "scope_project_coupled"
    assert store.get_memory(stored.id).scope is MemoryScope.PROJECT


def test_update_pinned_only(store: MemoryStore) -> None:
    """A pin toggle changes only the flag."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    assert store.update_memory(stored.id, pinned=True).pinned is True


def test_update_unknown_raises_key_error(store: MemoryStore) -> None:
    """Updating a missing memory raises KeyError."""
    with pytest.raises(KeyError, match="unknown memory: ghost"):
        store.update_memory("ghost", pinned=True)


def test_delete_is_hard(store: MemoryStore) -> None:
    """User delete removes the row entirely and immediately (spec 3.6)."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    store.delete_memory(stored.id)
    assert store.get_memory(stored.id) is None
    assert store.list_memories() == []


def test_delete_unknown_is_a_noop(store: MemoryStore) -> None:
    """Deleting an unknown id does not raise."""
    store.delete_memory("ghost")


def test_mark_used_increments_usage(store: MemoryStore) -> None:
    """Marking a row used records last_used_at and bumps use_count (spec 6)."""
    stored = store.add_memory(Memory(content="x", scope=MemoryScope.GLOBAL))
    store.mark_used([stored.id], now=5000.0)
    row = store.get_memory(stored.id)
    assert row.use_count == 1
    assert row.last_used_at == 5000.0


# --- Retention (spec section 3) ---------------------------------------------


def test_pinned_rows_never_expire(store: MemoryStore) -> None:
    """A pinned, ancient, never-used row survives the sweep (spec 3.1)."""
    stored = store.add_memory(
        Memory(content="keep", scope=MemoryScope.GLOBAL, pinned=True, created_at=0.0)
    )
    assert store.sweep_retention(now=1000 * DAY).soft_deleted == 0
    assert store.get_memory(stored.id) is not None


def test_never_used_idle_row_is_soft_deleted(store: MemoryStore) -> None:
    """A never-used row past the idle threshold is soft-deleted (spec 3.2)."""
    config = RetentionConfig(retention_idle_days=365.0)
    stored = store.add_memory(Memory(content="stale", scope=MemoryScope.GLOBAL, created_at=0.0))
    report = store.sweep_retention(now=400 * DAY, config=config)
    assert report.soft_deleted == 1
    assert report.per_scope["global"].soft_deleted == 1
    assert store.get_memory(stored.id) is None


def test_recently_created_row_survives(store: MemoryStore) -> None:
    """A young never-used row is kept (below the idle threshold)."""
    stored = store.add_memory(
        Memory(content="fresh", scope=MemoryScope.GLOBAL, created_at=399 * DAY)
    )
    assert store.sweep_retention(now=400 * DAY).soft_deleted == 0
    assert store.get_memory(stored.id) is not None


def test_used_then_idle_row_expires_on_longer_threshold(store: MemoryStore) -> None:
    """A used row expires only after the longer used-then-idle window (spec 3.3)."""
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
    assert store.sweep_retention(now=700 * DAY, config=config).soft_deleted == 0
    assert store.get_memory(stored.id) is not None
    assert store.sweep_retention(now=800 * DAY, config=config).soft_deleted == 1
    assert store.get_memory(stored.id) is None


def test_tombstoned_rows_hard_delete_after_grace(store: MemoryStore) -> None:
    """A soft-deleted row is purged once past the grace window (spec 3.4)."""
    config = RetentionConfig(retention_idle_days=365.0, purge_grace_days=30.0)
    store.add_memory(Memory(content="stale", scope=MemoryScope.GLOBAL, created_at=0.0))

    first = store.sweep_retention(now=400 * DAY, config=config)
    assert first.soft_deleted == 1 and first.hard_deleted == 0
    assert store.sweep_retention(now=420 * DAY, config=config).hard_deleted == 0
    assert store.sweep_retention(now=440 * DAY, config=config).hard_deleted == 1


def test_sweep_is_idempotent_at_a_fixed_now(store: MemoryStore) -> None:
    """Running the sweep twice at the same instant is a no-op the second time."""
    config = RetentionConfig(retention_idle_days=365.0)
    store.add_memory(Memory(content="stale", scope=MemoryScope.GLOBAL, created_at=0.0))
    store.add_memory(Memory(content="fresh", scope=MemoryScope.GLOBAL, created_at=399 * DAY))

    first = store.sweep_retention(now=400 * DAY, config=config)
    second = store.sweep_retention(now=400 * DAY, config=config)
    assert first.soft_deleted == 1
    assert (second.soft_deleted, second.hard_deleted, second.cap_evicted) == (0, 0, 0)


def test_cap_evicts_lowest_value_rows_first(store: MemoryStore) -> None:
    """Over the per-scope cap, the lowest-value non-pinned rows are evicted (spec 3.5)."""
    config = RetentionConfig(max_rows_per_scope=2)
    keep_pinned = store.add_memory(
        Memory(content="pinned", scope=MemoryScope.GLOBAL, pinned=True, created_at=500 * DAY)
    )
    keep_used = store.add_memory(
        Memory(
            content="used",
            scope=MemoryScope.GLOBAL,
            created_at=500 * DAY,
            last_used_at=500 * DAY,
            use_count=9,
        )
    )
    evict = store.add_memory(
        Memory(content="idle", scope=MemoryScope.GLOBAL, created_at=500 * DAY, use_count=0)
    )

    report = store.sweep_retention(now=500 * DAY, config=config)
    assert report.cap_evicted == 1
    assert report.per_scope["global"].cap_evicted == 1
    assert store.get_memory(evict.id) is None
    assert store.get_memory(keep_pinned.id) is not None
    assert store.get_memory(keep_used.id) is not None


# --- Indexed write path and retrieval ordering (spec sections 1, 2, 6) ------


def test_add_embeds_indexes_and_records_model(factory: _Factory) -> None:
    """A create embeds the content, records the model, and indexes the vector."""
    store, index, embedder = factory.open_indexed()
    stored = store.add_memory(Memory(content="Prefers metric units.", scope=MemoryScope.GLOBAL))
    assert stored.embedding_model == embedder.model_id
    (vector,) = embedder.embed([stored.content])
    hits = index.query(vector, project_id=None, top_k=5)
    assert hits and hits[0].memory_id == stored.id


def test_indexed_update_content_reembeds(factory: _Factory) -> None:
    """Editing content re-embeds inline, recording the model, and reindexes."""
    store, index, embedder = factory.open_indexed()
    stored = store.add_memory(Memory(content="Old wording.", scope=MemoryScope.GLOBAL))
    updated = store.update_memory(stored.id, content="Totally new wording.")

    assert updated.embedding_model == embedder.model_id
    (new_vector,) = embedder.embed(["Totally new wording."])
    top = index.query(new_vector, project_id=None, top_k=1)
    assert top and top[0].memory_id == stored.id
    assert top[0].similarity == pytest.approx(1.0, abs=1e-6)


def test_indexed_scope_move_repartitions(factory: _Factory) -> None:
    """Moving a memory into a project re-partitions its vector to that project."""
    store, index, embedder = factory.open_indexed()
    stored = store.add_memory(Memory(content="Was global.", scope=MemoryScope.GLOBAL))
    moved = store.update_memory(stored.id, scope=MemoryScope.PROJECT, project_id="proj-work")

    (vector,) = embedder.embed([moved.content])
    global_ids = {h.memory_id for h in index.query(vector, project_id=None, top_k=50)}
    project_ids = {h.memory_id for h in index.query(vector, project_id="proj-work", top_k=50)}
    assert moved.id not in global_ids
    assert moved.id in project_ids


def test_indexed_delete_removes_vector(factory: _Factory) -> None:
    """Forgetting a memory drops both the row and its vector (spec 3.6)."""
    store, index, embedder = factory.open_indexed()
    stored = store.add_memory(Memory(content="Forget me.", scope=MemoryScope.GLOBAL))
    (vector,) = embedder.embed([stored.content])
    assert index.query(vector, project_id=None, top_k=5)

    store.delete_memory(stored.id)
    assert store.get_memory(stored.id) is None
    assert index.query(vector, project_id=None, top_k=5) == []


def test_indexed_retention_soft_delete_removes_vector(factory: _Factory) -> None:
    """A retention soft-delete pulls the vector so it can no longer be recalled (spec 3.4)."""
    store, index, embedder = factory.open_indexed()
    stored = store.add_memory(
        Memory(content="Ancient note.", scope=MemoryScope.GLOBAL, created_at=0.0)
    )
    (vector,) = embedder.embed([stored.content])
    assert index.query(vector, project_id=None, top_k=5)

    report = store.sweep_retention(now=RetentionConfig().retention_idle_days * DAY + 1.0)
    assert report.soft_deleted == 1
    assert index.query(vector, project_id=None, top_k=5) == []


def test_retrieval_ordering_is_nearest_first(factory: _Factory) -> None:
    """The composed index ranks a memory's own content first (retrieval ordering)."""
    store, index, embedder = factory.open_indexed()
    facts = {
        "prefers metric units": None,
        "deploys on tuesdays": None,
        "likes strong coffee": None,
    }
    for text in facts:
        facts[text] = store.add_memory(Memory(content=text, scope=MemoryScope.GLOBAL)).id

    (query_vector,) = embedder.embed(["deploys on tuesdays"])
    hits = index.query(query_vector, project_id=None, top_k=3)
    assert hits[0].memory_id == facts["deploys on tuesdays"]
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-6)


# --- Construction and selection ---------------------------------------------


def test_sql_store_rejects_lone_embedder(tmp_path) -> None:
    """The SQL store demands embedder and index together, like the in-memory double."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'lone.db'}"
    with pytest.raises(ValueError, match="together"):
        SqlMemoryStore(db_url, embedder=DeterministicEmbedder())
    with pytest.raises(ValueError, match="together"):
        SqlMemoryStore(db_url, index=InMemoryVectorIndex())


def test_build_memory_store_memory_literal() -> None:
    """The literal ``memory`` URL yields the in-memory double."""
    assert isinstance(build_memory_store("memory"), InMemoryMemoryStore)


def test_build_memory_store_sqlite_is_durable(tmp_path) -> None:
    """A sqlite URL yields a migrated, durable SqlMemoryStore."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'build.db'}"
    assert isinstance(build_memory_store(db_url), SqlMemoryStore)


def test_build_memory_store_rejects_unknown_scheme() -> None:
    """An unrecognized URL scheme fails loudly, like build_store."""
    with pytest.raises(ValueError, match="unsupported DATABASE_URL scheme"):
        build_memory_store("mysql://localhost/db")
