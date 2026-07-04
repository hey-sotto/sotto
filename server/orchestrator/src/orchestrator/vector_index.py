# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Vector index abstraction and its backends (docs/specs/memory.md section 2).

Memory recall is a similarity search, and this module owns the index that search
runs against. It hides the vector store behind one :class:`VectorIndex` contract
with three implementations that must agree: an in-memory double for tests and
local development, a SQLite-native store backed by the ``sqlite-vec`` ``vec0``
virtual table, and a Postgres store backed by ``pgvector``. :func:`build_vector_index`
selects one from a database URL exactly as :func:`orchestrator.sql_store.build_store`
selects a chat store, so the two persistence layers key off the same URL.

Two properties are load-bearing and identical across all three backends:

- **The scope pre-filter (spec section 2.2).** :meth:`VectorIndex.query` applies
  the global-plus-own-project candidate boundary *before* the top-k cut, so a
  forbidden project's memory can never occupy a slot and then be dropped.
  Filtering after retrieval both leaks and starves recall, so it is forbidden.
  This is the boundary the adversarial scope-leakage test (issue #81) builds on.
- **The similarity unit (spec section 2.5).** Every backend returns cosine
  similarity normalized to ``[0, 1]`` via ``1 - distance / 2`` on a cosine
  distance in ``[0, 2]``, so a caller compares hits from any backend against the
  same threshold. The locked metric is cosine and the locked dimension is
  :data:`~orchestrator.memory.EMBEDDING_DIM` (768).

Each backend owns its own idempotent schema (a ``CREATE ... IF NOT EXISTS`` on
open) rather than an Alembic migration: the durable memory row table does not
exist in SQL yet, so folding the vector store into the shared migration history
belongs with the memory store backend that lands later. Until then the index is
a self-contained component keyed only by ``memory_id``.
"""

from __future__ import annotations

import struct
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Engine, event, text

from orchestrator.db import make_engine, resolve_database_url, to_sync_url
from orchestrator.memory import (
    EMBEDDING_DIM,
    MemoryId,
    MemoryScope,
    validate_scope_coupling,
)
from orchestrator.store import ProjectId

# Database backends the vector index supports, keyed by the URL scheme prefix,
# mirroring orchestrator.sql_store._SUPPORTED_SCHEMES so an unrecognized scheme
# fails loudly at open rather than as a late query error.
_SUPPORTED_SCHEMES = frozenset({"sqlite", "postgresql"})

# Postgres HNSW candidate-list size for the scoped scan (spec section 5,
# memory.ef_search default). Raised inside the retrieval transaction so the
# partial-index scan returns enough candidates under a selective scope filter.
_PG_EF_SEARCH = 40


@dataclass(slots=True)
class VectorHit:
    """One retrieval result from the index (spec section 6, the hit shape).

    Arguments:
        memory_id: The id of the matched memory row.
        similarity: Cosine similarity normalized to ``[0, 1]``, where 1 is
            identical, so hits from any backend compare against one threshold.
    """

    memory_id: MemoryId
    similarity: float


def _similarity_from_distance(distance: float) -> float:
    """Normalize a cosine distance in ``[0, 2]`` to similarity in ``[0, 1]``.

    Both SQL backends and the in-memory double funnel through this one mapping
    (spec section 2.5, ``1 - d/2``) so no backend drifts on units.

    Arguments:
        distance: A cosine distance, 0 for identical and 2 for opposite.

    Returns:
        The normalized cosine similarity.
    """
    return 1.0 - distance / 2.0


def _validate_embedding(embedding: Sequence[float]) -> None:
    """Reject an embedding whose length is not the locked dimension.

    Arguments:
        embedding: The vector to check.

    Raises:
        ValueError: If the length is not :data:`~orchestrator.memory.EMBEDDING_DIM`.
    """
    if len(embedding) != EMBEDDING_DIM:
        raise ValueError(f"embedding must have {EMBEDDING_DIM} components, got {len(embedding)}")


def _validate_top_k(top_k: int) -> None:
    """Reject a non-positive top-k.

    Arguments:
        top_k: The requested number of nearest neighbors.

    Raises:
        ValueError: If ``top_k`` is less than 1.
    """
    if top_k < 1:
        raise ValueError(f"top_k must be at least 1, got {top_k}")


def _in_scope(
    row_scope: str, row_project: ProjectId | None, query_project: ProjectId | None
) -> bool:
    """Return whether a stored row is visible to a chat in ``query_project``.

    The reference form of the scope predicate every backend expresses in SQL: a
    chat sees every global row plus the project rows of exactly its own project,
    and a no-project chat sees global rows only (spec section 2.2).

    Arguments:
        row_scope: The stored row's scope value.
        row_project: The stored row's project id, or None.
        query_project: The chat's project id, or None for a no-project chat.

    Returns:
        True if the row is within the chat's candidate set.
    """
    if row_scope == MemoryScope.GLOBAL:
        return True
    return query_project is not None and row_project == query_project


class VectorIndex(ABC):
    """Abstract interface for the memory similarity index (spec section 2).

    The in-memory double and the two SQL backends satisfy the same contract, so
    the memory store never depends on a backend. Upsert and a scope-pre-filtered
    top-k query are the foundation; the memory store layered on top applies the
    similarity threshold and the token budget.
    """

    @abstractmethod
    def upsert(
        self,
        memory_id: MemoryId,
        embedding: Sequence[float],
        *,
        scope: MemoryScope,
        project_id: ProjectId | None,
    ) -> None:
        """Insert or replace one memory's vector and its scope metadata.

        Arguments:
            memory_id: The memory row's id, the vector's primary key.
            embedding: The L2-normalized vector, of the locked dimension.
            scope: The memory's scope, stored so the query can pre-filter on it.
            project_id: The owning project when scope is project, else None.
                Coupled to scope like the memory record itself.

        Raises:
            ValueError: If the embedding dimension is wrong.
            MemoryValidationError: If scope and project_id are not coupled.
        """

    @abstractmethod
    def delete(self, memory_id: MemoryId) -> None:
        """Remove one memory's vector.

        Arguments:
            memory_id: The id to remove. An unknown id is a no-op.
        """

    @abstractmethod
    def query(
        self,
        embedding: Sequence[float],
        *,
        project_id: ProjectId | None,
        top_k: int,
    ) -> list[VectorHit]:
        """Return the top-k nearest vectors within the chat's scope (spec 2.2).

        The scope boundary is applied as a pre-filter during the search, before
        the top-k cut, so a forbidden project's vector can never take a slot.

        Arguments:
            embedding: The query vector, of the locked dimension.
            project_id: The chat's project id, or None for a no-project chat.
            top_k: The maximum number of hits to return.

        Returns:
            Up to ``top_k`` hits, similarity-descending.

        Raises:
            ValueError: If the embedding dimension is wrong or ``top_k`` < 1.
        """


class InMemoryVectorIndex(VectorIndex):
    """A pure-Python VectorIndex for development and fast tests.

    It computes true cosine similarity per candidate and is the reference the SQL
    backends must match, so the contract test can assert all three agree.
    """

    def __init__(self) -> None:
        """Initialize an empty index."""
        self._rows: dict[MemoryId, tuple[list[float], MemoryScope, ProjectId | None]] = {}

    def upsert(
        self,
        memory_id: MemoryId,
        embedding: Sequence[float],
        *,
        scope: MemoryScope,
        project_id: ProjectId | None,
    ) -> None:
        """Store a vector in memory. See VectorIndex.upsert."""
        _validate_embedding(embedding)
        validate_scope_coupling(scope, project_id)
        self._rows[memory_id] = (list(embedding), scope, project_id)

    def delete(self, memory_id: MemoryId) -> None:
        """Drop a vector. See VectorIndex.delete."""
        self._rows.pop(memory_id, None)

    def query(
        self,
        embedding: Sequence[float],
        *,
        project_id: ProjectId | None,
        top_k: int,
    ) -> list[VectorHit]:
        """Rank in-scope vectors by cosine similarity. See VectorIndex.query."""
        _validate_embedding(embedding)
        _validate_top_k(top_k)
        hits: list[VectorHit] = []
        for memory_id, (vector, scope, row_project) in self._rows.items():
            if not _in_scope(scope, row_project, project_id):
                continue
            similarity = _similarity_from_distance(_cosine_distance(embedding, vector))
            hits.append(VectorHit(memory_id=memory_id, similarity=similarity))
        # Descending by similarity; the id breaks ties so the order is total and
        # stable, matching how the SQL backends' ORDER BY resolves equal distances.
        hits.sort(key=lambda hit: (hit.similarity, hit.memory_id), reverse=True)
        return hits[:top_k]


def _cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Return the cosine distance in ``[0, 2]`` between two vectors.

    Computed as ``1 - cosine_similarity`` from the raw dot product and norms, so
    it is correct whether or not the inputs are unit vectors. A zero-norm vector
    has no direction, so its distance is the maximal 2.

    Arguments:
        a: The first vector.
        b: The second vector.

    Returns:
        The cosine distance.
    """
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 2.0
    return 1.0 - dot / (norm_a * norm_b)


def _pack(embedding: Sequence[float]) -> bytes:
    """Pack a vector as the little-endian float32 blob ``sqlite-vec`` expects."""
    return struct.pack(f"<{len(embedding)}f", *embedding)


# Partition values that encode a memory's visibility as one non-null string the
# query can match with ``=``. A global row lands in :data:`_GLOBAL_PARTITION`; a
# project row lands in its ``project_id`` under the :data:`_PROJECT_PARTITION_PREFIX`
# namespace. Namespacing the project id is load-bearing for the isolation
# invariant: it makes a project partition value structurally distinct from the
# global one, so a client-controlled ``project_id`` (which is a free-form string,
# not validated to be a UUID) can never collide with the global sentinel and get a
# project row scanned as global. Both values are non-null, sidestepping
# ``sqlite-vec``'s rejection of NULL in a plain metadata column.
_GLOBAL_PARTITION = "__sotto_global__"
_PROJECT_PARTITION_PREFIX = "project:"


def _project_partition(project_id: ProjectId) -> str:
    """Return the namespaced partition value for a project row."""
    return f"{_PROJECT_PARTITION_PREFIX}{project_id}"


def _partition(scope: MemoryScope, project_id: ProjectId | None) -> str:
    """Return the visibility partition a memory belongs to (spec section 2.2)."""
    if scope is MemoryScope.PROJECT:
        return _project_partition(project_id)  # type: ignore[arg-type]
    return _GLOBAL_PARTITION


class SqliteVecVectorIndex(VectorIndex):
    """A VectorIndex backed by the ``sqlite-vec`` ``vec0`` virtual table.

    The extension is loaded on every new connection (SQLite forgets loaded
    extensions per connection), and the ``vec0`` table is created idempotently on
    open.

    Enforcing the scope pre-filter needs care on ``sqlite-vec`` 0.1.9, and this is
    the fallback spec section 10 anticipated. The engine applies a *single*
    equality on the ``PARTITION KEY`` as a true pre-filter (it prunes to that one
    partition before the scan), but a cross-partition ``OR`` (global *or* this
    project) is not pushed down: it takes the k globally-nearest vectors first and
    drops the out-of-scope ones after, which starves allowed rows of their slots.
    So visibility is encoded in one partition column, :data:`_GLOBAL_PARTITION`
    for global rows and the namespaced ``project:<project_id>`` for project rows
    (:func:`_project_partition`), and a project chat's query runs two
    single-partition KNN scans (its own project and the global partition) and
    merges them. Namespacing the project id keeps a project partition structurally
    distinct from the global one, so a free-form ``project_id`` can never collide
    with the sentinel and land a project row in the global scan. Each scan is a
    real pre-filter, so a forbidden project's vectors are never even scanned, and
    merging two exact top-k sets yields the exact top-k of their union.
    """

    def __init__(self, db_url: str) -> None:
        """Open the index against a synchronous SQLite URL.

        Arguments:
            db_url: A SQLAlchemy SQLite URL. Async drivers are normalized to sync.
        """
        self._engine = make_engine(to_sync_url(db_url))
        _register_sqlite_vec(self._engine)
        with self._engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_vec USING vec0("
                "  memory_id TEXT PRIMARY KEY,"
                f"  embedding FLOAT[{EMBEDDING_DIM}] distance_metric=cosine,"
                "  partition TEXT PARTITION KEY"
                ")"
            )

    def upsert(
        self,
        memory_id: MemoryId,
        embedding: Sequence[float],
        *,
        scope: MemoryScope,
        project_id: ProjectId | None,
    ) -> None:
        """Insert or replace a vector row. See VectorIndex.upsert."""
        _validate_embedding(embedding)
        validate_scope_coupling(scope, project_id)
        blob = _pack(embedding)
        partition = _partition(scope, project_id)
        # vec0 has no ON CONFLICT, so replace by delete-then-insert in one
        # transaction to keep upsert atomic.
        with self._engine.begin() as conn:
            conn.exec_driver_sql("DELETE FROM memory_vec WHERE memory_id = ?", (memory_id,))
            conn.exec_driver_sql(
                "INSERT INTO memory_vec(memory_id, embedding, partition) VALUES (?, ?, ?)",
                (memory_id, blob, partition),
            )

    def delete(self, memory_id: MemoryId) -> None:
        """Drop a vector row. See VectorIndex.delete."""
        with self._engine.begin() as conn:
            conn.exec_driver_sql("DELETE FROM memory_vec WHERE memory_id = ?", (memory_id,))

    def query(
        self,
        embedding: Sequence[float],
        *,
        project_id: ProjectId | None,
        top_k: int,
    ) -> list[VectorHit]:
        """Run a scope-filtered KNN. See VectorIndex.query."""
        _validate_embedding(embedding)
        _validate_top_k(top_k)
        blob = _pack(embedding)
        # One single-partition scan per visible partition: the global partition
        # always, plus this chat's own project partition when it has one. Each is
        # a true pre-filter, so a forbidden project is never scanned.
        partitions = [_GLOBAL_PARTITION]
        if project_id is not None:
            partitions.append(_project_partition(project_id))
        sql = (
            "SELECT memory_id, distance FROM memory_vec "
            "WHERE embedding MATCH ? AND k = ? AND partition = ? "
            "ORDER BY distance"
        )
        rows: list[tuple[str, float]] = []
        with self._engine.connect() as conn:
            for partition in partitions:
                rows.extend(conn.exec_driver_sql(sql, (blob, top_k, partition)).fetchall())
        # Merge the per-partition top-k sets: the exact top-k of the union is a
        # subset of the union of each partition's top-k, so a global sort and cut
        # is exact.
        rows.sort(key=lambda row: row[1])
        return [
            VectorHit(memory_id=row[0], similarity=_similarity_from_distance(row[1]))
            for row in rows[:top_k]
        ]


def _register_sqlite_vec(engine: Engine) -> None:
    """Load the ``sqlite-vec`` extension on every connection of an engine.

    SQLite scopes a loaded extension to its connection, so the load is attached
    as a connect listener rather than run once. Extension loading is enabled only
    for the duration of the load and disabled again immediately.

    Arguments:
        engine: The SQLite engine to attach the loader to.
    """
    import sqlite_vec

    @event.listens_for(engine, "connect")
    def _load(dbapi_connection: object, _record: object) -> None:
        dbapi_connection.enable_load_extension(True)  # type: ignore[attr-defined]
        sqlite_vec.load(dbapi_connection)
        dbapi_connection.enable_load_extension(False)  # type: ignore[attr-defined]


class PgVectorIndex(VectorIndex):
    """A VectorIndex backed by Postgres and the ``pgvector`` extension.

    The vector column and the partial per-scope HNSW cosine indexes are created
    idempotently on open (spec section 2.4). The ``pgvector`` type is registered
    on every connection so a Python list adapts to a ``vector`` parameter and the
    ``<=>`` cosine-distance operator is available.
    """

    def __init__(self, db_url: str) -> None:
        """Open the index against a synchronous Postgres URL.

        Arguments:
            db_url: A SQLAlchemy Postgres URL. Async drivers are normalized to
                sync.
        """
        sync_url = to_sync_url(db_url)
        # The extension must exist before the vector type can be registered on a
        # connection, so create it on a throwaway engine first. Registering the
        # type on a fresh database would otherwise fail looking the type up.
        bootstrap = make_engine(sync_url)
        with bootstrap.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        bootstrap.dispose()

        self._engine = make_engine(sync_url)
        _register_pgvector(self._engine)
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS memory_vec ("
                    "  memory_id text PRIMARY KEY,"
                    f"  embedding vector({EMBEDDING_DIM}) NOT NULL,"
                    "  scope text NOT NULL,"
                    "  project_id text"
                    ")"
                )
            )
            # Partial per-scope HNSW indexes so a selective scope filter stays
            # recall-stable, plus a project lookup index (spec section 2.4).
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS memory_vec_global_hnsw ON memory_vec "
                    "USING hnsw (embedding vector_cosine_ops) WHERE scope = 'global'"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS memory_vec_project_hnsw ON memory_vec "
                    "USING hnsw (embedding vector_cosine_ops) WHERE scope = 'project'"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS memory_vec_project_id ON memory_vec "
                    "(project_id) WHERE scope = 'project'"
                )
            )

    def upsert(
        self,
        memory_id: MemoryId,
        embedding: Sequence[float],
        *,
        scope: MemoryScope,
        project_id: ProjectId | None,
    ) -> None:
        """Insert or replace a vector row. See VectorIndex.upsert."""
        _validate_embedding(embedding)
        validate_scope_coupling(scope, project_id)
        with self._engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO memory_vec (memory_id, embedding, scope, project_id) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (memory_id) DO UPDATE SET "
                "  embedding = EXCLUDED.embedding,"
                "  scope = EXCLUDED.scope,"
                "  project_id = EXCLUDED.project_id",
                (memory_id, _to_pgvector(embedding), str(scope), project_id),
            )

    def delete(self, memory_id: MemoryId) -> None:
        """Drop a vector row. See VectorIndex.delete."""
        with self._engine.begin() as conn:
            conn.exec_driver_sql("DELETE FROM memory_vec WHERE memory_id = %s", (memory_id,))

    def query(
        self,
        embedding: Sequence[float],
        *,
        project_id: ProjectId | None,
        top_k: int,
    ) -> list[VectorHit]:
        """Run a scope-filtered KNN. See VectorIndex.query."""
        _validate_embedding(embedding)
        _validate_top_k(top_k)
        query_vector = _to_pgvector(embedding)
        if project_id is None:
            predicate = "scope = 'global'"
            params: tuple[object, ...] = (query_vector, query_vector, top_k)
        else:
            predicate = "(scope = 'global' OR (scope = 'project' AND project_id = %s))"
            params = (query_vector, project_id, query_vector, top_k)
        sql = (
            "SELECT memory_id, embedding <=> %s AS distance FROM memory_vec "
            f"WHERE {predicate} "
            "ORDER BY embedding <=> %s LIMIT %s"
        )
        with self._engine.begin() as conn:
            # ef_search must be set inside the transaction that runs the scan.
            conn.exec_driver_sql(f"SET LOCAL hnsw.ef_search = {_PG_EF_SEARCH}")
            rows = conn.exec_driver_sql(sql, params).fetchall()
        return [
            VectorHit(memory_id=row[0], similarity=_similarity_from_distance(row[1]))
            for row in rows
        ]


def _to_pgvector(embedding: Sequence[float]) -> object:
    """Wrap a vector in pgvector's ``Vector`` so it binds as a ``vector`` param.

    A bare Python list would be adapted as a Postgres ``double precision[]``,
    which has no ``<=>`` operator, so the query would fail to type-check. The
    ``Vector`` wrapper pins the parameter to the ``vector`` type. Imported lazily
    because ``pgvector`` is only present in the Postgres install extra.

    Arguments:
        embedding: The vector to bind.

    Returns:
        A ``pgvector.Vector`` wrapping the embedding.
    """
    from pgvector import Vector

    return Vector(list(embedding))


def _register_pgvector(engine: Engine) -> None:
    """Register the ``pgvector`` type on every connection of an engine.

    Registration teaches psycopg to adapt a Python list to a ``vector`` parameter
    and to parse a ``vector`` result, and it is per-connection, so it is attached
    as a connect listener.

    Arguments:
        engine: The Postgres engine to attach the registration to.
    """
    from pgvector.psycopg import register_vector

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection: object, _record: object) -> None:
        register_vector(dbapi_connection)


def build_vector_index(db_url: str | None = None) -> VectorIndex:
    """Select and build the vector index from a database URL (spec section 2).

    The literal URL ``memory`` yields an :class:`InMemoryVectorIndex`; a
    ``sqlite`` URL yields the ``sqlite-vec`` backend and a ``postgresql`` URL the
    ``pgvector`` backend, matching how :func:`orchestrator.sql_store.build_store`
    selects a chat store so both key off the same URL. Any other scheme is a
    startup error rather than a late query failure. When ``db_url`` is None it is
    resolved from the environment.

    Arguments:
        db_url: A SQLAlchemy URL, the literal ``memory``, or None to resolve from
            the environment.

    Returns:
        The selected, ready-to-use vector index.

    Raises:
        ValueError: If the URL scheme is neither ``sqlite`` nor ``postgresql``
            (nor the literal ``memory``).
    """
    url = db_url if db_url is not None else resolve_database_url()
    if url == "memory":
        return InMemoryVectorIndex()
    scheme = url.partition("+")[0].partition("://")[0]
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"unsupported DATABASE_URL scheme: {scheme!r}; expected one of "
            "'sqlite', 'postgresql', or the literal 'memory'"
        )
    sync_url = to_sync_url(url)
    if scheme == "sqlite":
        return SqliteVecVectorIndex(sync_url)
    return PgVectorIndex(sync_url)
