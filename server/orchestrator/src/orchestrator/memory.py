# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Canonical memory schema and retention model (docs/specs/memory.md).

This module lands the embedding-agnostic foundation of the Phase 6 global-memory
feature: the durable memory record (spec section 1), the scope coupling and the
no-leakage candidate filter that keeps one project's facts out of another's chats
(spec section 2), the store interface every backend implements (spec section 6),
and the conservative retention model that keeps the store from growing without
bound (spec section 3). The in-memory :class:`InMemoryMemoryStore` here is the
test double and local-development backend, mirroring :mod:`orchestrator.store`.

The :class:`InMemoryMemoryStore` optionally composes an
:class:`~orchestrator.embedding.Embedder` and a
:class:`~orchestrator.vector_index.VectorIndex` (issue #83): when both are wired,
a create embeds the content and upserts its vector, a content edit re-embeds, a
scope or project move re-partitions the vector, and delete (and the retention
sweep's soft-delete) drop the vector so a forgotten memory leaves nothing to
recall (spec sections 1, 2, 3). When no embedder is wired the store keeps its
plain, index-free behavior: a content edit only marks the embedding stale
(``embedding_model`` reset to empty) for a later re-embed sweep. Still out of
scope here: the durable SQLite (``sqlite-vec``) and Postgres (``pgvector``)
backends with their Alembic migration.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from orchestrator.store import ProjectId

if TYPE_CHECKING:
    # Imported for annotations only; a runtime import would be circular because
    # embedding.py and vector_index.py both import from this module.
    from orchestrator.embedding import Embedder
    from orchestrator.vector_index import VectorIndex

logger = logging.getLogger(__name__)

type MemoryId = str

# Locked canonical embedding dimension (spec section 4). Truncation for the
# on-device fallback is a downstream concern and does not change the stored dim.
EMBEDDING_DIM = 768

# Content bounds (spec section 1.1): plain prose, 1 to 2000 chars.
MIN_CONTENT_CHARS = 1
MAX_CONTENT_CHARS = 2000

# Seconds in a day, so retention thresholds read in days (spec section 3).
_SECONDS_PER_DAY = 86_400.0


class MemoryScope(StrEnum):
    """The hard retrieval boundary for a memory (spec section 2.1)."""

    GLOBAL = "global"
    PROJECT = "project"


class MemorySource(StrEnum):
    """How a memory came to exist (spec section 1.1)."""

    USER = "user"
    ASSISTANT = "assistant"
    IMPORT = "import"


class MemoryValidationError(ValueError):
    """A memory violates the store boundary invariants (spec sections 1.1, 7).

    Carries a stable ``code`` so the management API can map it to the documented
    422 error envelope without string matching.

    Arguments:
        code: Stable machine-readable error code, e.g. ``scope_project_coupled``.
        message: Human-readable explanation.
    """

    def __init__(self, code: str, message: str) -> None:
        """Store the code alongside the human-readable message."""
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class Memory:
    """A durable, cross-chat memory record (spec section 1.2).

    The ``embedding`` vector is intentionally absent: it lives in the vector
    index keyed by ``id``, so this record stays cheap to serialize and impossible
    to leak over the wire by accident.

    Arguments:
        content: The memory itself, plain prose, 1 to 2000 chars. The only
            embedded text and what is injected into the prompt.
        scope: The retrieval boundary, global or project.
        project_id: Owning project when scope is project, else None. Coupled to
            scope; see :func:`validate_scope_coupling`.
        source: How the memory was created.
        id: Stable UUIDv4 primary key, client-visible.
        embedding_model: Model id and revision that produced the vector, or empty
            when the vector is missing or stale and awaits a re-embed.
        created_at: Unix seconds when the row was inserted.
        updated_at: Unix seconds, bumped on any content or scope edit.
        last_used_at: Unix seconds when last injected into a prompt, or None.
        use_count: Times injected into a prompt; drives retention and ranking.
        pinned: When true, never auto-expired by retention.
    """

    content: str
    scope: MemoryScope
    project_id: ProjectId | None = None
    source: MemorySource = MemorySource.USER
    id: MemoryId = field(default_factory=lambda: str(uuid.uuid4()))
    embedding_model: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_used_at: float | None = None
    use_count: int = 0
    pinned: bool = False


@dataclass(slots=True)
class MemoryHit:
    """A retrieval result: a memory and its normalized similarity (spec 6).

    Arguments:
        memory: The retrieved memory record.
        similarity: Cosine similarity in [0, 1], where 1 is identical.
    """

    memory: Memory
    similarity: float


@dataclass(frozen=True, slots=True)
class RetentionConfig:
    """Tunable retention thresholds (spec section 5, retention keys).

    Defaults are the contract baseline; every backend honors the same keys and
    defaults. Retrieval-time knobs (``top_k``, ``min_similarity``, and the like)
    are not retention concerns and are configured where retrieval lands.

    Arguments:
        retention_idle_days: Never-used expiry threshold (spec 3.2).
        retention_unused_days: Used-then-idle expiry threshold (spec 3.3).
        purge_grace_days: Soft-delete to hard-delete window (spec 3.4).
        max_rows_per_scope: Per-scope cap before value-ranked eviction (spec 3.5).
        sweep_interval_hours: Retention sweep cadence, honored by the scheduler.
    """

    retention_idle_days: float = 365.0
    retention_unused_days: float = 730.0
    purge_grace_days: float = 30.0
    max_rows_per_scope: int = 2000
    sweep_interval_hours: float = 24.0


@dataclass(slots=True)
class ScopeRetention:
    """Per-scope retention outcome for one sweep (spec section 3).

    Arguments:
        soft_deleted: Rows tombstoned this sweep by an age threshold.
        hard_deleted: Tombstoned rows purged this sweep after the grace window.
        cap_evicted: Rows tombstoned this sweep to bring the scope under its cap.
    """

    soft_deleted: int = 0
    hard_deleted: int = 0
    cap_evicted: int = 0


@dataclass(slots=True)
class RetentionReport:
    """Aggregate and per-scope outcome of one retention sweep (spec section 3).

    Arguments:
        soft_deleted: Total rows tombstoned by an age threshold this sweep.
        hard_deleted: Total tombstoned rows purged this sweep.
        cap_evicted: Total rows tombstoned by a per-scope cap this sweep.
        per_scope: Outcome keyed by scope key (``global`` or ``project:<id>``).
    """

    soft_deleted: int = 0
    hard_deleted: int = 0
    cap_evicted: int = 0
    per_scope: dict[str, ScopeRetention] = field(default_factory=dict)


def validate_scope_coupling(scope: MemoryScope, project_id: ProjectId | None) -> None:
    """Reject an invalid scope/project pairing (spec section 1.1).

    A global memory must have no project; a project memory must name one. Any
    other pairing is rejected at the store boundary and, in the SQL backends, by
    a DB CHECK constraint.

    Arguments:
        scope: The memory scope.
        project_id: The owning project id, or None.

    Raises:
        MemoryValidationError: If scope and project_id are not coupled.
    """
    if scope is MemoryScope.GLOBAL and project_id is not None:
        raise MemoryValidationError(
            "scope_project_coupled", "a global memory must not carry a project_id"
        )
    if scope is MemoryScope.PROJECT and project_id is None:
        raise MemoryValidationError(
            "scope_project_coupled", "a project memory requires a project_id"
        )


def validate_content(content: str) -> None:
    """Reject content outside the 1 to 2000 char bound (spec section 1.1).

    Arguments:
        content: The memory text.

    Raises:
        MemoryValidationError: If the content is empty or too long.
    """
    if len(content) < MIN_CONTENT_CHARS:
        raise MemoryValidationError("content_empty", "memory content must not be empty")
    if len(content) > MAX_CONTENT_CHARS:
        raise MemoryValidationError(
            "content_too_long", f"memory content exceeds {MAX_CONTENT_CHARS} chars"
        )


def is_in_scope(memory: Memory, project_id: ProjectId | None) -> bool:
    """Return whether a memory is visible to a chat in ``project_id`` (spec 2.2).

    A chat sees every global memory, plus the project memories of exactly its own
    project. A no-project chat (``project_id`` is None) sees global memories only
    and never any project-scoped memory of any project.

    Arguments:
        memory: The candidate memory.
        project_id: The chat's project, or None for a no-project chat.

    Returns:
        True if the memory is within the chat's scope set.
    """
    if memory.scope is MemoryScope.GLOBAL:
        return True
    return project_id is not None and memory.project_id == project_id


def scope_candidates(memories: Iterable[Memory], project_id: ProjectId | None) -> list[Memory]:
    """Pre-filter memories to the scope candidate set for a chat (spec 2.2).

    This is the load-bearing no-leakage boundary. It MUST be applied before any
    top-k similarity cut so a forbidden project's memory can never occupy a slot
    and then be dropped; filtering after retrieval both leaks and starves recall.
    The vector backends express the same predicate inside the KNN query; this
    pure function is the reference the adversarial test (issue #81) asserts on.

    Arguments:
        memories: The candidate memories to filter.
        project_id: The chat's project, or None for a no-project chat.

    Returns:
        The memories visible to the chat, order preserved.
    """
    return [m for m in memories if is_in_scope(m, project_id)]


def _scope_key(memory: Memory) -> str:
    """Return the retention grouping key for a memory (``global``/``project:id``)."""
    if memory.scope is MemoryScope.GLOBAL:
        return "global"
    return f"project:{memory.project_id}"


def scope_key(scope: MemoryScope, project_id: ProjectId | None) -> str:
    """Return the retention grouping key for a scope/project pair.

    The public form of :func:`_scope_key` a backend can call without a whole
    :class:`Memory`, so the SQL store and the in-memory double bucket a retention
    sweep's outcome by exactly the same key (``global`` or ``project:<id>``).

    Arguments:
        scope: The memory scope.
        project_id: The owning project id when scope is project, else None.

    Returns:
        The scope's grouping key.
    """
    if scope is MemoryScope.GLOBAL:
        return "global"
    return f"project:{project_id}"


def select_expired(
    memories: Iterable[Memory], now: float, config: RetentionConfig
) -> list[MemoryId]:
    """Return the ids of live, unpinned memories that have aged out (spec 3.2, 3.3).

    The age rule every backend applies so the in-memory double and the SQL store
    make identical soft-delete decisions. Pinned rows are never candidates
    (spec 3.1); the caller has already excluded tombstoned rows.

    Arguments:
        memories: The live memories to test.
        now: The sweep time in Unix seconds.
        config: The retention thresholds.

    Returns:
        The ids of the memories to soft-delete this sweep.
    """
    return [m.id for m in memories if not m.pinned and _is_expired(m, now, config)]


def select_cap_evictions(memories: Iterable[Memory], config: RetentionConfig) -> list[MemoryId]:
    """Return the ids to evict so each over-cap scope drops under its cap (spec 3.5).

    Per-scope, once the live row count exceeds ``max_rows_per_scope`` the
    lowest-value non-pinned rows are evicted first, value ranked by
    ``(use_count, last_used_at)`` ascending so the least-used, longest-idle rows
    sort first. Pinned rows are exempt and never evicted. The caller passes the
    live rows (after this sweep's soft-deletes), so both backends converge on the
    same victims.

    Arguments:
        memories: The live, non-tombstoned memories.
        config: The retention thresholds carrying the per-scope cap.

    Returns:
        The ids of the memories to evict this sweep.
    """
    by_scope: dict[str, list[Memory]] = {}
    for memory in memories:
        by_scope.setdefault(_scope_key(memory), []).append(memory)

    victims: list[MemoryId] = []
    for rows in by_scope.values():
        overflow = len(rows) - config.max_rows_per_scope
        if overflow <= 0:
            continue
        evictable = [r for r in rows if not r.pinned]
        # Ascending by value so the least valuable rows sort first: value is
        # (pinned, use_count, last_used_at) descending, nulls last.
        evictable.sort(key=lambda r: (r.use_count, r.last_used_at or 0.0))
        victims.extend(r.id for r in evictable[:overflow])
    return victims


class MemoryStore(ABC):
    """Abstract interface for durable memory persistence (spec section 6).

    Two concrete backends (SQLite + ``sqlite-vec``, Postgres + ``pgvector``) plus
    this in-memory double satisfy the same contract, so callers never depend on a
    backend. A store optionally composes an embedder and a vector index: when both
    are wired it embeds content on the write path and keeps the index in step on
    create, edit, delete, and the retention sweep. Similarity recall itself is not
    a method of this interface; it lives in
    :class:`~orchestrator.memory_retrieval.MemoryRetriever`, which reads the same
    index the store fills.
    """

    def close(self) -> None:  # noqa: B027 - an intentional optional no-op hook, not abstract
        """Release the store's backing resources (issue #312).

        A no-op by default (the in-memory double holds nothing to release); the
        SQL-backed store overrides this to dispose its engine so a panic lock can
        release the database file for the encrypted volume to unmount.
        """

    @abstractmethod
    def add_memory(self, memory: Memory) -> Memory:
        """Validate scope/project coupling and content, then persist the row.

        Arguments:
            memory: The memory to store. Its ``id`` and timestamps are honored.

        Returns:
            The stored memory.

        Raises:
            MemoryValidationError: If coupling or content is invalid.
        """

    @abstractmethod
    def get_memory(self, memory_id: MemoryId) -> Memory | None:
        """Fetch a live memory by id.

        Arguments:
            memory_id: Identifier of the memory to fetch.

        Returns:
            The memory, or None if it is unknown or soft-deleted.
        """

    @abstractmethod
    def list_memories(
        self,
        scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
    ) -> list[Memory]:
        """List live memories for management, filtered but not similarity-ranked.

        Arguments:
            scope: Restrict to this scope, or None for any scope.
            project_id: Restrict to this project, or None for any project.

        Returns:
            The matching live memories.
        """

    @abstractmethod
    def update_memory(
        self,
        memory_id: MemoryId,
        *,
        content: str | None = None,
        scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
        pinned: bool | None = None,
    ) -> Memory:
        """Edit a memory in place, enforcing coupling and bumping ``updated_at``.

        Editing ``content`` marks the embedding stale so the re-embed sweep
        (issue #80) recomputes it. Only fields that are passed change.

        Arguments:
            memory_id: Identifier of the memory to edit.
            content: New content, or None to leave unchanged.
            scope: New scope, or None to leave unchanged.
            project_id: New project id, or None to leave unchanged. Because None
                is also the valid value for a global memory, callers change scope
                and project together.
            pinned: New pinned flag, or None to leave unchanged.

        Returns:
            The updated memory.

        Raises:
            KeyError: If the memory does not exist.
            MemoryValidationError: If the edit violates coupling or content bounds.
        """

    @abstractmethod
    def delete_memory(self, memory_id: MemoryId) -> None:
        """Hard-delete a memory and its vector immediately (spec section 3.6).

        Arguments:
            memory_id: Identifier of the memory to delete. Unknown ids are a
                no-op.
        """

    @abstractmethod
    def mark_used(self, memory_ids: Iterable[MemoryId], now: float) -> None:
        """Record that memories were injected into a prompt (spec section 6).

        Called after the token-budget cut so a row dropped by the budget is not
        credited. Sets ``last_used_at`` and increments ``use_count``.

        Arguments:
            memory_ids: Ids of the memories actually injected.
            now: Injection time in Unix seconds.
        """

    @abstractmethod
    def sweep_retention(self, now: float, config: RetentionConfig | None = None) -> RetentionReport:
        """Apply the retention model and return per-scope counts (spec section 3).

        Idempotent: running twice at the same ``now`` performs no further work on
        the second call.

        Arguments:
            now: Current time in Unix seconds.
            config: Retention thresholds, or None for the contract defaults.

        Returns:
            The aggregate and per-scope retention outcome.
        """


class InMemoryMemoryStore(MemoryStore):
    """In-memory MemoryStore for development and fast tests.

    Soft-deleted rows are hidden from reads but kept with a tombstone timestamp
    until the grace window elapses, mirroring the SQL backends' ``deleted_at``
    column so the sync layer and the user have a window to object before a purge.

    Wiring an ``embedder`` and ``index`` (issue #83) turns on the write path: a
    create embeds and indexes the content, a content edit re-embeds, a scope or
    project move re-partitions the vector, and every delete (user or retention)
    drops the vector so nothing forgotten can still surface in a recall. The two
    are wired together or not at all; a lone one is a construction error.
    """

    def __init__(
        self,
        *,
        embedder: Embedder | None = None,
        index: VectorIndex | None = None,
    ) -> None:
        """Initialize empty row and tombstone tables and the optional index wiring.

        Arguments:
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
        self._rows: dict[MemoryId, Memory] = {}
        self._deleted_at: dict[MemoryId, float] = {}
        self._embedder = embedder
        self._index = index
        # FastAPI runs the sync management handlers and the threadpool-dispatched
        # recall on multiple worker threads, so every read and write of the shared
        # row/tombstone tables is serialized under this lock. Without it a
        # concurrent list while another request adds or deletes could raise
        # "dictionary changed size during iteration", and racing use_count bumps
        # could drop updates. The lock is non-reentrant, so the private helpers
        # (_deindex, _cap_evictions) assume the caller already holds it.
        self._lock = threading.Lock()

    def add_memory(self, memory: Memory) -> Memory:
        """Validate and persist a memory. See MemoryStore.add_memory."""
        validate_scope_coupling(memory.scope, memory.project_id)
        validate_content(memory.content)
        stored = replace(memory)
        with self._lock:
            if self._embedder is not None and self._index is not None:
                # Embed and index before persisting the row so a backend failure
                # (embed or upsert) leaves no dangling row the index could never
                # resolve. The store computed the vector, so it records which model
                # produced it (spec section 1.1), overriding whatever the caller
                # passed.
                vector = self._embedder.embed([stored.content])[0]
                stored = replace(stored, embedding_model=self._embedder.model_id)
                self._index.upsert(
                    stored.id, vector, scope=stored.scope, project_id=stored.project_id
                )
            self._rows[stored.id] = stored
        return replace(stored)

    def get_memory(self, memory_id: MemoryId) -> Memory | None:
        """Fetch a live memory by id. See MemoryStore.get_memory."""
        with self._lock:
            if memory_id in self._deleted_at:
                return None
            row = self._rows.get(memory_id)
            return replace(row) if row is not None else None

    def list_memories(
        self,
        scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
    ) -> list[Memory]:
        """List live, filtered memories. See MemoryStore.list_memories."""
        rows = []
        with self._lock:
            for memory_id, row in self._rows.items():
                if memory_id in self._deleted_at:
                    continue
                if scope is not None and row.scope is not scope:
                    continue
                if project_id is not None and row.project_id != project_id:
                    continue
                rows.append(replace(row))
        return rows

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
        with self._lock:
            row = self._rows.get(memory_id)
            if row is None or memory_id in self._deleted_at:
                raise KeyError(f"unknown memory: {memory_id}")

            new_scope = scope if scope is not None else row.scope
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
                # model (spec section 1.1); without one it marks the vector stale
                # for a later re-embed sweep.
                new_model = self._embedder.model_id if self._embedder is not None else ""
                new_updated = _monotonic_after(row.updated_at)
            if scope is not None or project_id is not None:
                new_updated = _monotonic_after(new_updated)

            updated = replace(
                row,
                content=new_content,
                scope=new_scope,
                project_id=new_project,
                pinned=pinned if pinned is not None else row.pinned,
                embedding_model=new_model,
                updated_at=new_updated,
            )
            # Keep the vector in step with the row: a content edit re-embeds, a
            # scope or project move re-partitions (spec sections 1.1, 2). A pin-only
            # change touches neither the text nor the scope, so the vector is left
            # alone. Embed and upsert before committing the row so a backend failure
            # leaves the prior row and its vector intact rather than a row whose
            # vector is stale.
            reindex = self._index is not None and (
                content is not None or scope is not None or project_id is not None
            )
            if reindex:
                assert self._embedder is not None and self._index is not None
                vector = self._embedder.embed([updated.content])[0]
                self._index.upsert(
                    memory_id, vector, scope=updated.scope, project_id=updated.project_id
                )
            self._rows[memory_id] = updated
            return replace(updated)

    def delete_memory(self, memory_id: MemoryId) -> None:
        """Hard-delete a memory. See MemoryStore.delete_memory."""
        with self._lock:
            self._rows.pop(memory_id, None)
            self._deleted_at.pop(memory_id, None)
            self._deindex(memory_id)

    def _deindex(self, memory_id: MemoryId) -> None:
        """Drop a row's vector when an index is wired; a no-op otherwise."""
        if self._index is not None:
            self._index.delete(memory_id)

    def mark_used(self, memory_ids: Iterable[MemoryId], now: float) -> None:
        """Record memories as injected. See MemoryStore.mark_used."""
        with self._lock:
            for memory_id in memory_ids:
                if memory_id in self._deleted_at:
                    continue
                row = self._rows.get(memory_id)
                if row is None:
                    continue
                row.last_used_at = now
                row.use_count += 1

    def sweep_retention(self, now: float, config: RetentionConfig | None = None) -> RetentionReport:
        """Apply the retention model. See MemoryStore.sweep_retention."""
        config = config or RetentionConfig()
        report = RetentionReport()

        def bucket(memory: Memory) -> ScopeRetention:
            return report.per_scope.setdefault(_scope_key(memory), ScopeRetention())

        with self._lock:
            # 1 and 2/3: age-based soft-delete of live, unpinned rows.
            live = [row for mid, row in self._rows.items() if mid not in self._deleted_at]
            for memory_id in select_expired(live, now, config):
                self._deleted_at[memory_id] = now
                # A soft-delete leaves the tombstone row but pulls the vector, so
                # an expired memory can no longer surface in a recall (spec 3.4).
                self._deindex(memory_id)
                report.soft_deleted += 1
                bucket(self._rows[memory_id]).soft_deleted += 1

            # 5: per-scope cap eviction of the lowest-value survivors, over the
            # rows still live after this sweep's soft-deletes.
            survivors = [row for mid, row in self._rows.items() if mid not in self._deleted_at]
            for memory_id in select_cap_evictions(survivors, config):
                self._deleted_at[memory_id] = now
                self._deindex(memory_id)
                report.cap_evicted += 1
                bucket(self._rows[memory_id]).cap_evicted += 1

            # 4: hard-delete tombstones older than the grace window.
            grace = config.purge_grace_days * _SECONDS_PER_DAY
            for memory_id in [mid for mid, ts in self._deleted_at.items() if now - ts > grace]:
                bucket(self._rows[memory_id]).hard_deleted += 1
                report.hard_deleted += 1
                del self._rows[memory_id]
                del self._deleted_at[memory_id]

        logger.info(
            "memory retention sweep: soft=%d cap=%d hard=%d",
            report.soft_deleted,
            report.cap_evicted,
            report.hard_deleted,
        )
        return report


def _is_expired(memory: Memory, now: float, config: RetentionConfig) -> bool:
    """Return whether a live, unpinned memory has aged out (spec 3.2, 3.3)."""
    if memory.use_count == 0:
        anchor = max(memory.last_used_at or memory.created_at, memory.created_at)
        return now - anchor > config.retention_idle_days * _SECONDS_PER_DAY
    last_used = memory.last_used_at if memory.last_used_at is not None else memory.created_at
    return now - last_used > config.retention_unused_days * _SECONDS_PER_DAY


def _monotonic_after(previous: float) -> float:
    """Return a wall-clock now that is strictly greater than ``previous``.

    Edits bump ``updated_at`` for last-write-wins sync, but two edits inside the
    same clock tick would otherwise tie. Nudge forward when the clock has not
    advanced so ``updated_at`` is strictly increasing per row.

    Arguments:
        previous: The row's current ``updated_at``.

    Returns:
        A timestamp strictly greater than ``previous``.
    """
    now = time.time()
    if now > previous:
        return now
    return previous + 1e-6
