# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""SQLAlchemy-backed MemoryStore and its store-selection factory.

``SqlMemoryStore`` implements the :class:`~orchestrator.memory.MemoryStore`
contract on top of the ``memory`` table in :mod:`orchestrator.models`. Like
:class:`~orchestrator.sql_store.SqlChatStore` and
:class:`~orchestrator.sql_audit.SqlAuditLog` it is the native SQLite store and,
pointed at a Postgres URL, the container store: one class, one schema, one set of
Alembic migrations. This closes the last named pre-1.0 completeness gap, that
memory persistence was in-memory only (CLAUDE.md).

The durable rows and the similarity index are two layers. This class owns the row
table (the client-facing :class:`~orchestrator.memory.Memory` fields plus a
``deleted_at`` tombstone); the 768-float vectors live in a
:class:`~orchestrator.vector_index.VectorIndex` keyed by ``id`` (memory.md
sections 1.2, 2). When an embedder and index are wired the store keeps the index
in step exactly as :class:`~orchestrator.memory.InMemoryMemoryStore` does: a
create embeds and upserts, a content edit re-embeds, a scope or project move
re-partitions, and every delete (user or retention soft-delete) drops the vector
so a forgotten memory leaves nothing to recall. When no embedder is wired the
store is plain and index-free, and a content edit marks the vector stale
(``embedding_model`` reset to empty) for a later re-embed sweep.

Retention (memory.md section 3) reuses the same pure decision helpers
(:func:`~orchestrator.memory.select_expired`,
:func:`~orchestrator.memory.select_cap_evictions`) the in-memory double uses, so
the two backends make byte-identical soft-delete, cap-eviction, and purge
decisions; the shared cross-backend contract test (memory.md section 8.1) holds
both to it.

:func:`build_memory_store` mirrors :func:`~orchestrator.sql_store.build_store`:
the literal ``memory`` yields the in-memory double, a ``sqlite`` or ``postgresql``
URL yields a migrated ``SqlMemoryStore``, and any other scheme is a startup error.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from orchestrator.db import make_engine, resolve_database_url, run_migrations, to_sync_url
from orchestrator.memory import (
    InMemoryMemoryStore,
    Memory,
    MemoryId,
    MemoryScope,
    MemorySource,
    MemoryStore,
    RetentionConfig,
    RetentionReport,
    ScopeRetention,
    _monotonic_after,
    scope_key,
    select_cap_evictions,
    select_expired,
    validate_content,
    validate_scope_coupling,
)
from orchestrator.models import Memory as MemoryRow
from orchestrator.store import ProjectId

if TYPE_CHECKING:
    from orchestrator.embedding import Embedder
    from orchestrator.vector_index import VectorIndex

# Database backends the SqlMemoryStore supports, keyed by the URL scheme prefix.
# The same set the chat and audit stores accept; the memory table shares the one
# schema and migration chain.
_SUPPORTED_SCHEMES = frozenset({"sqlite", "postgresql"})

# Seconds in a day, so the purge grace window reads in days (memory.md section 3).
_SECONDS_PER_DAY = 86_400.0


class SqlMemoryStore(MemoryStore):
    """A durable MemoryStore backed by SQLAlchemy (SQLite or Postgres)."""

    def __init__(
        self,
        db_url: str,
        *,
        embedder: Embedder | None = None,
        index: VectorIndex | None = None,
    ) -> None:
        """Open the store against a synchronous database URL.

        Arguments:
            db_url: A SQLAlchemy URL. Async drivers are normalized to sync.
            embedder: The embedder that turns content into a vector on the write
                path, or None for the plain index-free store.
            index: The vector index the store keeps in step with its rows, or None.

        Raises:
            ValueError: If exactly one of ``embedder`` and ``index`` is given; a
                store with an embedder but nowhere to put vectors, or an index it
                cannot fill, is never a valid configuration.
        """
        if (embedder is None) != (index is None):
            raise ValueError("embedder and index must be provided together")
        self._engine = make_engine(to_sync_url(db_url))
        self._session_factory = sessionmaker(bind=self._engine)
        self._embedder = embedder
        self._index = index

    def close(self) -> None:
        """Dispose the engine, releasing the database connections (issue #312)."""
        self._engine.dispose()

    def add_memory(self, memory: Memory) -> Memory:
        """Validate and persist a memory. See MemoryStore.add_memory."""
        validate_scope_coupling(memory.scope, memory.project_id)
        validate_content(memory.content)
        stored = replace(memory)
        if self._embedder is not None and self._index is not None:
            # Embed and index before persisting the row so a backend failure (embed
            # or upsert) leaves no dangling row the index could never resolve. The
            # store computed the vector, so it records which model produced it
            # (memory.md section 1.1), overriding whatever the caller passed.
            vector = self._embedder.embed([stored.content])[0]
            stored = replace(stored, embedding_model=self._embedder.model_id)
            self._index.upsert(stored.id, vector, scope=stored.scope, project_id=stored.project_id)
        with self._session_factory.begin() as session:
            session.add(_to_row(stored))
        return replace(stored)

    def get_memory(self, memory_id: MemoryId) -> Memory | None:
        """Fetch a live memory by id. See MemoryStore.get_memory."""
        with self._session_factory() as session:
            row = self._live_row(session, memory_id)
            return _to_memory(row) if row is not None else None

    def list_memories(
        self,
        scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
    ) -> list[Memory]:
        """List live, filtered memories. See MemoryStore.list_memories."""
        stmt = (
            select(MemoryRow)
            .where(MemoryRow.deleted_at.is_(None))
            .order_by(MemoryRow.created_at.asc(), MemoryRow.id.asc())
        )
        if scope is not None:
            stmt = stmt.where(MemoryRow.scope == scope.value)
        if project_id is not None:
            stmt = stmt.where(MemoryRow.project_id == project_id)
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
        return [_to_memory(row) for row in rows]

    def update_memory(
        self,
        memory_id: MemoryId,
        *,
        content: str | None = None,
        scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
        pinned: bool | None = None,
    ) -> Memory:
        """Edit a memory in place. See MemoryStore.update_memory."""
        with self._session_factory.begin() as session:
            row = self._live_row(session, memory_id)
            if row is None:
                raise KeyError(f"unknown memory: {memory_id}")

            new_scope = scope if scope is not None else MemoryScope(row.scope)
            new_project = project_id if project_id is not None else row.project_id
            # A global edit clears the project; without this a scope flip to global
            # would keep a stale project_id and fail coupling for the wrong reason.
            if scope is MemoryScope.GLOBAL and project_id is None:
                new_project = None
            validate_scope_coupling(new_scope, new_project)

            new_content = row.content
            new_model = row.embedding_model
            new_updated = row.updated_at
            if content is not None:
                validate_content(content)
                new_content = content
                # With an embedder wired the store re-embeds inline and records the
                # model (memory.md section 1.1); without one it marks the vector
                # stale for a later re-embed sweep.
                new_model = self._embedder.model_id if self._embedder is not None else ""
                new_updated = _monotonic_after(row.updated_at)
            if scope is not None or project_id is not None:
                new_updated = _monotonic_after(new_updated)

            # Keep the vector in step with the row: a content edit re-embeds, a
            # scope or project move re-partitions (memory.md sections 1.1, 2). A
            # pin-only change touches neither the text nor the scope, so the vector
            # is left alone. Embed and upsert before mutating the row so an embed
            # failure rolls the transaction back with the prior row and vector
            # intact rather than leaving a row whose vector is stale.
            reindex = self._index is not None and (
                content is not None or scope is not None or project_id is not None
            )
            if reindex:
                assert self._embedder is not None and self._index is not None
                vector = self._embedder.embed([new_content])[0]
                self._index.upsert(memory_id, vector, scope=new_scope, project_id=new_project)

            row.content = new_content
            row.scope = new_scope.value
            row.project_id = new_project
            row.pinned = pinned if pinned is not None else row.pinned
            row.embedding_model = new_model
            row.updated_at = new_updated
            return _to_memory(row)

    def delete_memory(self, memory_id: MemoryId) -> None:
        """Hard-delete a memory. See MemoryStore.delete_memory."""
        with self._session_factory.begin() as session:
            session.execute(delete(MemoryRow).where(MemoryRow.id == memory_id))
        self._deindex(memory_id)

    def mark_used(self, memory_ids: Iterable[MemoryId], now: float) -> None:
        """Record memories as injected. See MemoryStore.mark_used."""
        with self._session_factory.begin() as session:
            for memory_id in memory_ids:
                row = self._live_row(session, memory_id)
                if row is None:
                    continue
                row.last_used_at = now
                row.use_count += 1

    def sweep_retention(self, now: float, config: RetentionConfig | None = None) -> RetentionReport:
        """Apply the retention model. See MemoryStore.sweep_retention."""
        config = config or RetentionConfig()
        report = RetentionReport()

        def bucket(row: MemoryRow) -> ScopeRetention:
            key = scope_key(MemoryScope(row.scope), row.project_id)
            return report.per_scope.setdefault(key, ScopeRetention())

        with self._session_factory.begin() as session:
            rows = {row.id: row for row in session.execute(select(MemoryRow)).scalars().all()}
            live = {rid: row for rid, row in rows.items() if row.deleted_at is None}

            # 1 and 2/3: age-based soft-delete of live, unpinned rows. A soft-delete
            # leaves the tombstone row but pulls the vector, so an expired memory can
            # no longer surface in a recall (memory.md section 3.4).
            live_memories = [_to_memory(row) for row in live.values()]
            for memory_id in select_expired(live_memories, now, config):
                rows[memory_id].deleted_at = now
                self._deindex(memory_id)
                report.soft_deleted += 1
                bucket(rows[memory_id]).soft_deleted += 1

            # 5: per-scope cap eviction of the lowest-value survivors, over the rows
            # still live after this sweep's soft-deletes.
            survivors = [_to_memory(row) for row in live.values() if row.deleted_at is None]
            for memory_id in select_cap_evictions(survivors, config):
                rows[memory_id].deleted_at = now
                self._deindex(memory_id)
                report.cap_evicted += 1
                bucket(rows[memory_id]).cap_evicted += 1

            # 4: hard-delete tombstones older than the grace window.
            grace = config.purge_grace_days * _SECONDS_PER_DAY
            for row in rows.values():
                if row.deleted_at is not None and now - row.deleted_at > grace:
                    bucket(row).hard_deleted += 1
                    report.hard_deleted += 1
                    self._deindex(row.id)
                    session.delete(row)

        return report

    def _live_row(self, session: object, memory_id: MemoryId) -> MemoryRow | None:
        """Return a memory row by id when it exists and is not tombstoned."""
        row = session.get(MemoryRow, memory_id)  # type: ignore[attr-defined]
        if row is None or row.deleted_at is not None:
            return None
        return row

    def _deindex(self, memory_id: MemoryId) -> None:
        """Drop a row's vector when an index is wired; a no-op otherwise."""
        if self._index is not None:
            self._index.delete(memory_id)


def _to_row(memory: Memory) -> MemoryRow:
    """Map a memory dataclass to a fresh, live table row."""
    return MemoryRow(
        id=memory.id,
        scope=memory.scope.value,
        project_id=memory.project_id,
        content=memory.content,
        source=memory.source.value,
        embedding_model=memory.embedding_model,
        created_at=memory.created_at,
        updated_at=memory.updated_at,
        last_used_at=memory.last_used_at,
        use_count=memory.use_count,
        pinned=memory.pinned,
        deleted_at=None,
    )


def _to_memory(row: MemoryRow) -> Memory:
    """Map a memory table row to its client-facing dataclass."""
    return Memory(
        content=row.content,
        scope=MemoryScope(row.scope),
        project_id=row.project_id,
        source=MemorySource(row.source),
        id=row.id,
        embedding_model=row.embedding_model,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_used_at=row.last_used_at,
        use_count=row.use_count,
        pinned=row.pinned,
    )


def build_memory_store(
    db_url: str | None = None,
    *,
    embedder: Embedder | None = None,
    index: VectorIndex | None = None,
) -> MemoryStore:
    """Select and build the process-wide MemoryStore from a database URL.

    Mirrors :func:`~orchestrator.sql_store.build_store`: the literal ``memory``
    yields an :class:`~orchestrator.memory.InMemoryMemoryStore`, a ``sqlite`` or
    ``postgresql`` URL yields a :class:`SqlMemoryStore` after applying the Alembic
    schema (the memory table shares the one migration chain), and any other scheme
    is a startup error rather than a late connection failure. When ``db_url`` is
    None it is resolved from the environment.

    The embedder and index are threaded through to whichever backend is built so a
    caller wires the same scope-filtered vector index into both the store and the
    per-turn retriever (memory.md sections 2, 6). Both are required together or not
    at all; the backend rejects a lone one.

    Arguments:
        db_url: A SQLAlchemy URL, the literal ``memory``, or None to resolve from
            the environment.
        embedder: The embedder for the write path, or None for the index-free
            store.
        index: The scope-filtered vector index, or None for the index-free store.

    Returns:
        The selected, ready-to-use MemoryStore.

    Raises:
        ValueError: If the URL scheme is neither ``sqlite`` nor ``postgresql``
            (nor the literal ``memory``).
    """
    url = db_url if db_url is not None else resolve_database_url()
    if url == "memory":
        return InMemoryMemoryStore(embedder=embedder, index=index)
    scheme = url.partition("+")[0].partition("://")[0]
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"unsupported DATABASE_URL scheme: {scheme!r}; expected one of "
            "'sqlite', 'postgresql', or the literal 'memory'"
        )
    sync_url = to_sync_url(url)
    run_migrations(sync_url)
    return SqlMemoryStore(sync_url, embedder=embedder, index=index)
