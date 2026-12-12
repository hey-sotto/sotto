# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The canonical sync store: the change log, LWW, tombstones, and the sequence.

This is the Mac's half of ``docs/specs/sync.md`` section 12. It owns the four
obligations the contract names (``apply_change``, ``changes_since``, ``head``,
``epoch``) plus the tombstone GC horizon of section 9.2, over one durable log the
phone replays by cursor.

The log is **compacted**: one row per entity id, holding that entity's latest
change and the ``seq`` it was assigned. A second write to the same id takes a new
``seq`` and replaces the row rather than appending a version, so a pull returns
each entity at most once and a phone that missed intermediate versions still
converges (LWW is whole-record, so an intermediate version has no standing). A
delete keeps the row as a tombstone with ``fields`` cleared, which is what makes
deletions replicate exactly like upserts.

Two backends satisfy the same :class:`SyncStore` contract and are exercised by one
shared suite (``tests/test_sync_store_contract.py``): :class:`InMemorySyncStore`
for development and tests, and :class:`SqlSyncStore` on SQLite (the native
default) or Postgres (the container variant).

Cascade deletes are made explicit on the wire (section 9.1): each row records the
id of the entity it hangs off (a chat's project, a message's chat, a scoped
toggle's or memory's project), so accepting a parent delete emits a real tombstone
per child, each with its own ``seq`` and each resolved by the same LWW rule, which
is why a child edited more recently elsewhere survives its parent's delete.
"""

from __future__ import annotations

import functools
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Concatenate, Final, Literal

from sqlalchemy import false, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker, undefer

from orchestrator.db import make_engine, resolve_database_url, run_migrations, to_sync_url
from orchestrator.models import SyncMeta as SyncMetaRow
from orchestrator.models import SyncRecord as SyncRecordRow
from orchestrator.sync import (
    Change,
    ChangeError,
    new_uuid7,
    now_ms,
    parent_of,
    validate_change,
    wins,
)

# The pull page size the Mac defaults to and the ceiling it caps a client's
# ``limit`` at (sync.md section 5.3).
DEFAULT_PULL_LIMIT: Final[int] = 500
MAX_PULL_LIMIT: Final[int] = 1000

# Tombstones are retained for 90 days, then collected (sync.md section 9.2).
TOMBSTONE_HORIZON_MS: Final[int] = 90 * 24 * 60 * 60 * 1000

# The entities whose deletion cascades to the rows hanging off them (section 9.1).
_CASCADING_ENTITIES: Final[frozenset[str]] = frozenset({"project", "chat"})

# Database backends the SqlSyncStore supports, keyed by the URL scheme prefix.
_SUPPORTED_SCHEMES: Final[frozenset[str]] = frozenset({"sqlite", "postgresql"})

# The single meta row's primary key: the store has exactly one epoch and one
# sequence counter, so the row is a fixed singleton rather than a keyed table.
_META_ID: Final[int] = 1

# How many times a write that lost a race for the sequence is retried, and the
# base backoff between attempts. Only SQLite can lose that race (see
# :meth:`SqlSyncStore.apply_change`), and a home appliance has a handful of
# writers, so a short bounded retry is enough.
_APPLY_ATTEMPTS: Final[int] = 5
_APPLY_BACKOFF_S: Final[float] = 0.01


@dataclass(slots=True)
class ApplyResult:
    """The outcome of applying one change (sync.md sections 5.6 and 12).

    Arguments:
        status: ``applied`` when the change won LWW and took a ``seq``, ``stale``
            when it lost, ``rejected`` when it is malformed.
        seq: The assigned sequence, set only when applied.
        winner: The stored record that beat a stale change, so the sender can
            reconcile without a round trip.
        reason: Why a rejected change was refused, naming the offending field.
        cascade: The tombstones this change triggered (section 9.1), each already
            applied and sequenced, in the order they were emitted.
    """

    status: Literal["applied", "stale", "rejected"]
    seq: int | None = None
    winner: Change | None = None
    reason: str | None = None
    cascade: list[Change] = field(default_factory=list)


class SyncStore(ABC):
    """The canonical change log the phone replicates from (sync.md section 12)."""

    def close(self) -> None:  # noqa: B027 - an intentional optional no-op hook, not abstract
        """Release the store's backing resources (issue #312).

        A no-op by default (the in-memory store holds nothing to release); the
        SQL-backed store overrides this to dispose its engine so a panic lock can
        release the database file for the encrypted volume to unmount.
        """

    @abstractmethod
    def bump_epoch(self) -> str:
        """Regenerate the store epoch, forcing every phone to full-resync.

        The epoch is minted once when the store is created (sync.md section 8) and
        regenerated on any event that can rewind ``seq``: a reset, a restore from
        backup, or a panic lock/restore (issue #312). On the next ``hello`` the
        phone sees an epoch it never synced against and sets ``full_resync = true``,
        the safety net against replaying stale ``seq`` values for different content.

        Returns:
            The new epoch (a fresh UUIDv7).
        """

    @abstractmethod
    def apply_change(self, change: Change) -> ApplyResult:
        """Apply one change under the LWW rule, assigning the next ``seq`` on a win.

        Runs as a single transaction: the sequence bump, the row write, and every
        cascade tombstone commit together or not at all. Idempotent by
        construction, since a change that ties its stored record does not beat it
        (sync.md section 4.1) and comes back ``stale``.

        Arguments:
            change: The candidate change, from the phone or from the Mac itself.

        Returns:
            The :class:`ApplyResult` describing what happened.
        """

    @abstractmethod
    def changes_since(
        self, since: int, limit: int = DEFAULT_PULL_LIMIT, *, entity: str | None = None
    ) -> list[Change]:
        """Return changes with ``seq`` greater than ``since``, ascending.

        Arguments:
            since: The client's cursor; 0 means "from the beginning".
            limit: Advisory page size, capped at :data:`MAX_PULL_LIMIT`.
            entity: Only this entity's records, when given. A reader that wants one
                entity uses it so no other record's payload is read (or decrypted).

        Returns:
            The page of changes, upserts and tombstones alike, each carrying its
            ``seq``.
        """

    @abstractmethod
    def head(self) -> int:
        """Return the current maximum ``seq`` (0 for an empty store)."""

    @abstractmethod
    def epoch(self) -> str:
        """Return the store epoch, minted once per store (sync.md section 8)."""

    @abstractmethod
    def gc_watermark(self) -> int:
        """Return the highest ``seq`` whose tombstone has been collected.

        A phone whose cursor is at or below this can no longer be brought current
        incrementally, because a delete it never saw is gone; the session turns
        that into ``full_resync`` (sync.md section 9.2). Zero means nothing has
        been collected yet.
        """

    @abstractmethod
    def gc_tombstones(
        self, now_ms: int | None = None, horizon_ms: int = TOMBSTONE_HORIZON_MS
    ) -> int:
        """Collect tombstones older than the retention horizon (section 9.2).

        Arguments:
            now_ms: The current time in Unix milliseconds; defaults to the clock.
            horizon_ms: The retention horizon; defaults to 90 days.

        Returns:
            How many tombstones were collected.
        """

    @abstractmethod
    def get(self, entity_id: str) -> Change | None:
        """Return the stored record for an id, tombstone included, or None."""


@dataclass(slots=True)
class _Row:
    """One stored record: the latest change for an id plus its cascade owner."""

    change: Change
    parent_id: str | None


def _locked[**P, R](method: Callable[Concatenate[Any, P], R]) -> Callable[Concatenate[Any, P], R]:
    """Run an :class:`InMemorySyncStore` method under the store's re-entrant lock."""

    @functools.wraps(method)
    def wrapper(self: Any, *args: P.args, **kwargs: P.kwargs) -> R:
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class InMemorySyncStore(SyncStore):
    """In-memory sync store for development and tests."""

    def __init__(self) -> None:
        """Start with an empty log, a zero sequence, and a fresh epoch."""
        self._rows: dict[str, _Row] = {}
        self._seq = 0
        self._epoch = new_uuid7()
        self._gc_watermark = 0
        # Sessions call the store from worker threads, so every public method
        # takes this lock. Re-entrant because the cascade re-enters apply_change.
        self._lock = threading.RLock()

    @_locked
    def apply_change(self, change: Change) -> ApplyResult:
        """Apply one change. See SyncStore.apply_change."""
        try:
            validate_change(change)
        except ChangeError as exc:
            return ApplyResult(status="rejected", reason=str(exc))

        existing = self._rows.get(change.id)
        stored = existing.change if existing is not None else None
        if not wins(change, stored):
            return ApplyResult(status="stale", winner=_copy(stored))

        self._seq += 1
        parent_id = parent_of(change) if not change.is_delete else _inherited_parent(existing)
        self._rows[change.id] = _Row(
            change=replace(
                change,
                seq=self._seq,
                fields=None if change.is_delete else dict(change.fields or {}),
            ),
            parent_id=parent_id,
        )
        if _cascades(change):
            cascade = self._cascade(change)
        else:
            cascade = self._catch_up_cascade(change, parent_id)
        return ApplyResult(status="applied", seq=self._rows[change.id].change.seq, cascade=cascade)

    @_locked
    def changes_since(
        self, since: int, limit: int = DEFAULT_PULL_LIMIT, *, entity: str | None = None
    ) -> list[Change]:
        """Return the next page of changes. See SyncStore.changes_since."""
        rows = sorted(
            (
                row.change
                for row in self._rows.values()
                if (row.change.seq or 0) > since and entity in (None, row.change.entity)
            ),
            key=lambda change: change.seq or 0,
        )
        return [_copy(change) for change in rows[: _page_size(limit)]]

    @_locked
    def head(self) -> int:
        """Return the current maximum seq. See SyncStore.head."""
        return self._seq

    @_locked
    def epoch(self) -> str:
        """Return the store epoch. See SyncStore.epoch."""
        return self._epoch

    @_locked
    def bump_epoch(self) -> str:
        """Regenerate the store epoch. See SyncStore.bump_epoch."""
        self._epoch = new_uuid7()
        return self._epoch

    @_locked
    def gc_watermark(self) -> int:
        """Return the collected-tombstone watermark. See SyncStore.gc_watermark."""
        return self._gc_watermark

    @_locked
    def gc_tombstones(
        self, now_ms: int | None = None, horizon_ms: int = TOMBSTONE_HORIZON_MS
    ) -> int:
        """Collect expired tombstones. See SyncStore.gc_tombstones."""
        cutoff = _cutoff(now_ms, horizon_ms)
        expired = [
            row
            for row in self._rows.values()
            if row.change.is_delete and row.change.updated_at < cutoff
        ]
        for row in expired:
            self._gc_watermark = max(self._gc_watermark, row.change.seq or 0)
            del self._rows[row.change.id]
        return len(expired)

    @_locked
    def get(self, entity_id: str) -> Change | None:
        """Return one stored record. See SyncStore.get."""
        row = self._rows.get(entity_id)
        return _copy(row.change) if row is not None else None

    def _catch_up_cascade(self, change: Change, parent_id: str | None) -> list[Change]:
        """Cascade a parent tombstone onto a child that arrived after it.

        See :func:`_late_child_tombstone` for why an already-deleted parent must
        still cascade onto a child that turns up afterwards.
        """
        if parent_id is None:
            return []
        parent = self._rows.get(parent_id)
        if parent is None:
            return []
        tombstone = _late_child_tombstone(change, parent.change)
        if tombstone is None:
            return []
        result = self.apply_change(tombstone)
        if result.status != "applied":
            return []
        return [_copy(self._rows[change.id].change), *result.cascade]

    def _cascade(self, trigger: Change) -> list[Change]:
        """Tombstone every live row hanging off a just-deleted parent."""
        emitted: list[Change] = []
        children = [
            row.change
            for row in self._rows.values()
            if row.parent_id == trigger.id and not row.change.is_delete
        ]
        for child in children:
            result = self.apply_change(_tombstone_for(child, trigger))
            if result.status != "applied":
                continue
            stored = self._rows[child.id].change
            emitted.append(_copy(stored))
            emitted.extend(result.cascade)
        return emitted


class SqlSyncStore(SyncStore):
    """A durable sync store backed by SQLAlchemy (SQLite or Postgres)."""

    def __init__(self, db_url: str) -> None:
        """Open the store and mint its epoch on first use.

        Arguments:
            db_url: A SQLAlchemy URL. Async drivers are normalized to sync.
        """
        self._engine = make_engine(to_sync_url(db_url))
        self._session_factory = sessionmaker(bind=self._engine)
        # Postgres serializes concurrent applies by locking the meta row before
        # reading anything. SQLite has no FOR UPDATE, and its driver opens
        # transactions deferred, so :meth:`apply_change` takes the database write
        # lock before its first read instead (:meth:`_hold_write_lock`).
        self._locks_rows = self._engine.dialect.name != "sqlite"
        self._ensure_meta()

    def apply_change(self, change: Change) -> ApplyResult:
        """Apply one change. See SyncStore.apply_change.

        On SQLite the write lock is taken before the first read, so the meta read,
        the LWW verdict and the ``seq`` bump are one serialized step and two
        writers can never read the same ``seq``. The retry covers only a
        transient ``database is locked`` (a writer that waited out the busy
        timeout), which re-reads the committed state on the next attempt.
        """
        try:
            validate_change(change)
        except ChangeError as exc:
            return ApplyResult(status="rejected", reason=str(exc))

        for attempt in range(_APPLY_ATTEMPTS):
            try:
                with self._session_factory.begin() as session:
                    self._hold_write_lock(session)
                    return self._apply(session, change)
            except OperationalError:
                if attempt == _APPLY_ATTEMPTS - 1:
                    raise
                # Back off a little so a burst of writers does not lockstep into
                # the same collision on every retry.
                time.sleep(_APPLY_BACKOFF_S * (attempt + 1))
        raise RuntimeError("unreachable: the retry loop returns or raises")

    def changes_since(
        self, since: int, limit: int = DEFAULT_PULL_LIMIT, *, entity: str | None = None
    ) -> list[Change]:
        """Return the next page of changes. See SyncStore.changes_since."""
        stmt = select(SyncRecordRow).where(SyncRecordRow.seq > since)
        if entity is not None:
            stmt = stmt.where(SyncRecordRow.entity == entity)
        stmt = (
            stmt.order_by(SyncRecordRow.seq)
            .limit(_page_size(limit))
            # The payload is deferred on the mapper; a pull is the one place that
            # wants every row's, so ask for it up front rather than per row.
            .options(undefer(SyncRecordRow.fields))
        )
        with self._session_factory() as session:
            return [_to_change(row) for row in session.execute(stmt).scalars().all()]

    def head(self) -> int:
        """Return the current maximum seq. See SyncStore.head."""
        with self._session_factory() as session:
            return self._meta(session).seq

    def epoch(self) -> str:
        """Return the store epoch. See SyncStore.epoch."""
        with self._session_factory() as session:
            return self._meta(session).epoch

    def bump_epoch(self) -> str:
        """Regenerate the store epoch. See SyncStore.bump_epoch."""
        new_epoch = new_uuid7()
        with self._session_factory.begin() as session:
            self._meta(session, for_update=True).epoch = new_epoch
        return new_epoch

    def close(self) -> None:
        """Dispose the engine, releasing the database connections (issue #312)."""
        self._engine.dispose()

    def gc_watermark(self) -> int:
        """Return the collected-tombstone watermark. See SyncStore.gc_watermark."""
        with self._session_factory() as session:
            return self._meta(session).gc_watermark

    def gc_tombstones(
        self, now_ms: int | None = None, horizon_ms: int = TOMBSTONE_HORIZON_MS
    ) -> int:
        """Collect expired tombstones. See SyncStore.gc_tombstones."""
        cutoff = _cutoff(now_ms, horizon_ms)
        stmt = select(SyncRecordRow).where(
            SyncRecordRow.deleted.is_(True), SyncRecordRow.updated_at < cutoff
        )
        with self._session_factory.begin() as session:
            expired = session.execute(stmt).scalars().all()
            if not expired:
                return 0
            meta = self._meta(session, for_update=True)
            meta.gc_watermark = max(meta.gc_watermark, *(row.seq for row in expired))
            for row in expired:
                session.delete(row)
            return len(expired)

    def get(self, entity_id: str) -> Change | None:
        """Return one stored record. See SyncStore.get."""
        with self._session_factory() as session:
            row = session.get(SyncRecordRow, entity_id)
            return _to_change(row) if row is not None else None

    def _apply(self, session: Session, change: Change) -> ApplyResult:
        """Apply a validated change inside an open transaction.

        The meta row is locked before the stored record is read, not just before
        the sequence is bumped, so two transactions applying changes to the same
        entity cannot both read the pre-write state, both decide they win, and
        have the loser overwrite the winner behind a higher ``seq``. That lock is
        a Postgres FOR UPDATE; SQLite has none, and resolves the same race
        optimistically through the retry in :meth:`apply_change`.
        """
        self._meta(session, for_update=True)
        existing = session.get(SyncRecordRow, change.id)
        stored = _to_envelope(existing) if existing is not None else None
        if not wins(change, stored):
            # Only the loser's reply carries the winning payload (section 5.4), so
            # this is the one place the comparison path reads (and so decrypts) it.
            winner = _to_change(existing) if existing is not None else None
            return ApplyResult(status="stale", winner=winner)

        seq = self._next_seq(session)
        parent_id = (
            parent_of(change)
            if not change.is_delete
            else (existing.parent_id if existing is not None else None)
        )
        if existing is None:
            existing = SyncRecordRow(id=change.id)
            session.add(existing)
        existing.entity = change.entity
        existing.deleted = change.is_delete
        existing.updated_at = change.updated_at
        existing.updated_by = change.updated_by
        existing.seq = seq
        existing.parent_id = parent_id
        existing.fields = None if change.is_delete else dict(change.fields or {})
        # Make the row visible to the cascade's own lookups within this transaction.
        session.flush()

        if _cascades(change):
            cascade = self._cascade(session, change)
        else:
            cascade = self._catch_up_cascade(session, change, parent_id)
        return ApplyResult(status="applied", seq=seq, cascade=cascade)

    def _catch_up_cascade(
        self, session: Session, change: Change, parent_id: str | None
    ) -> list[Change]:
        """Cascade a parent tombstone onto a child that arrived after it.

        See :func:`_late_child_tombstone` for why an already-deleted parent must
        still cascade onto a child that turns up afterwards.
        """
        if parent_id is None:
            return []
        parent = session.get(SyncRecordRow, parent_id)
        if parent is None:
            return []
        tombstone = _late_child_tombstone(change, _to_envelope(parent))
        if tombstone is None:
            return []
        result = self._apply(session, tombstone)
        if result.status != "applied":
            return []
        # The child has just been tombstoned in place, so its row carries no
        # payload and the envelope render is the whole record.
        row = session.get(SyncRecordRow, change.id)
        return [_to_envelope(row), *result.cascade] if row is not None else result.cascade

    def _cascade(self, session: Session, trigger: Change) -> list[Change]:
        """Tombstone every live row hanging off a just-deleted parent."""
        stmt = (
            select(SyncRecordRow)
            .where(SyncRecordRow.parent_id == trigger.id, SyncRecordRow.deleted.is_(False))
            .order_by(SyncRecordRow.seq)
        )
        emitted: list[Change] = []
        for row in session.execute(stmt).scalars().all():
            result = self._apply(session, _tombstone_for(_to_envelope(row), trigger))
            if result.status != "applied":
                continue
            # Same as the catch-up path: the row is a tombstone by now, so its
            # envelope is the whole record and its payload need never be read.
            emitted.append(_to_envelope(row))
            emitted.extend(result.cascade)
        return emitted

    def _hold_write_lock(self, session: Session) -> None:
        """On SQLite, take the database write lock before the first read.

        pysqlite opens its transaction only at the first write, so without this
        two transactions read the same meta ``seq`` and one loses on the unique
        index. An ``UPDATE`` of the store's own meta table that matches no row
        opens the transaction and takes SQLite's write lock. Postgres locks the
        meta row in :meth:`_meta` instead.

        Arguments:
            session: The open transactional session, before its first read.
        """
        if not self._locks_rows:
            session.execute(
                update(SyncMetaRow)
                .where(false())
                .values(seq=SyncMetaRow.seq)
                .execution_options(synchronize_session=False)
            )

    def _next_seq(self, session: Session) -> int:
        """Bump and return the global sequence inside the open transaction."""
        meta = self._meta(session, for_update=True)
        meta.seq += 1
        return meta.seq

    def _meta(self, session: Session, *, for_update: bool = False) -> SyncMetaRow:
        """Return the singleton meta row, optionally locked for update."""
        row = session.get(SyncMetaRow, _META_ID, with_for_update=for_update and self._locks_rows)
        if row is None:  # pragma: no cover - the constructor guarantees the row
            raise RuntimeError("sync_meta row is missing; the store was not initialized")
        return row

    def _ensure_meta(self) -> None:
        """Create the singleton meta row with a fresh epoch on first open.

        Two processes opening the same fresh store race here. The loser's whole
        transaction rolls back on the primary-key collision and it simply adopts
        the winner's epoch, which is what the phone will be told either way.
        """
        try:
            with self._session_factory.begin() as session:
                if session.get(SyncMetaRow, _META_ID) is None:
                    session.add(SyncMetaRow(id=_META_ID, epoch=new_uuid7(), seq=0, gc_watermark=0))
        except IntegrityError:
            pass


def build_sync_store(db_url: str | None = None) -> SyncStore:
    """Select and build the process-wide SyncStore from a database URL.

    Mirrors :func:`~orchestrator.sql_store.build_store`: the literal ``memory``
    yields an :class:`InMemorySyncStore`, a ``sqlite`` or ``postgresql`` URL
    yields a :class:`SqlSyncStore` after applying the Alembic schema (the sync
    tables share the one migration chain), and any other scheme is a startup error
    rather than a late connection failure.

    Arguments:
        db_url: A SQLAlchemy URL, the literal ``memory``, or None to resolve from
            the environment.

    Returns:
        The selected, ready-to-use SyncStore.

    Raises:
        ValueError: If the URL scheme is neither ``sqlite`` nor ``postgresql``
            (nor the literal ``memory``).
    """
    url = db_url if db_url is not None else resolve_database_url()
    if url == "memory":
        return InMemorySyncStore()
    scheme = url.partition("+")[0].partition("://")[0]
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"unsupported DATABASE_URL scheme: {scheme!r}; expected one of "
            "'sqlite', 'postgresql', or the literal 'memory'"
        )
    sync_url = to_sync_url(url)
    run_migrations(sync_url)
    return SqlSyncStore(sync_url)


def _cascades(change: Change) -> bool:
    """Whether accepting this change should tombstone the rows hanging off it."""
    return change.is_delete and change.entity in _CASCADING_ENTITIES


def _late_child_tombstone(child: Change, parent: Change) -> Change | None:
    """Return the cascade tombstone a late-arriving child owes its parent.

    A child can arrive after its parent's delete (an out-of-order push, section
    7.6). The contract says to accept and store it, and it also says LWW must be
    deterministic across insert order (section 12): had the child arrived first,
    the parent's delete would have cascaded onto it. So the child is stored, then
    immediately tombstoned by the same cascade rule, unless the child's own clock
    beats the parent's delete, in which case it legitimately outlives it.

    Arguments:
        child: The just-applied child change.
        parent: The stored parent record.

    Returns:
        The tombstone to apply, or None when the parent is live or the child wins.
    """
    if not parent.is_delete:
        return None
    tombstone = _tombstone_for(child, parent)
    return tombstone if wins(tombstone, child) else None


def _tombstone_for(child: Change, trigger: Change) -> Change:
    """Build a child's cascade tombstone from the triggering parent delete.

    The clock and the requesting device are the parent's, so a child edited more
    recently on another device wins the normal LWW comparison and survives
    (sync.md section 9.1).
    """
    return Change(
        entity=child.entity,
        id=child.id,
        op="delete",
        updated_at=trigger.updated_at,
        updated_by=trigger.updated_by,
    )


def _inherited_parent(existing: _Row | None) -> str | None:
    """Return the cascade owner a delete inherits from the row it tombstones."""
    return existing.parent_id if existing is not None else None


def _page_size(limit: int) -> int:
    """Clamp a client-supplied pull limit into the allowed range (section 5.3)."""
    if limit <= 0:
        return DEFAULT_PULL_LIMIT
    return min(limit, MAX_PULL_LIMIT)


def _cutoff(now: int | None, horizon_ms: int) -> int:
    """Return the LWW clock below which a tombstone is collectable."""
    return (now if now is not None else now_ms()) - horizon_ms


def _copy(change: Change | None) -> Change | None:
    """Return a detached copy so a caller cannot mutate stored state."""
    if change is None:
        return None
    return replace(change, fields=dict(change.fields) if change.fields is not None else None)


def _to_envelope(row: SyncRecordRow) -> Change:
    """Render one stored row without reading its payload.

    Every decision the store makes about a stored record (the LWW comparison of
    section 4.1, whether a parent is already a tombstone, what entity a cascade
    tombstone is for) keys on the envelope alone, never on field content. Leaving
    ``fields`` unread is load-bearing under store encryption (issue #370): reading
    that column decrypts it, so a metadata-only decision would otherwise need the
    session key and would fail on a locked or mismatched key even though it has no
    use for the plaintext. The rendered change carries no payload, so it is for
    internal comparison only, never for the wire.
    """
    return Change(
        entity=row.entity,
        id=row.id,
        op="delete" if row.deleted else "upsert",
        updated_at=row.updated_at,
        updated_by=row.updated_by,
        seq=row.seq,
    )


def _to_change(row: SyncRecordRow) -> Change:
    """Render one stored row as a change record, payload included.

    Raises:
        ValueError: When the stored payload is not a JSON object, which is what an
            encrypted envelope looks like once ``SOTTO_STORE_ENCRYPTION`` is turned
            back off over a sealed store. Named explicitly rather than left to fail
            deep inside ``dict()``, because the operator's fix (re-arm encryption
            and supply the key) is not guessable from the generic error.
    """
    payload = None if row.deleted else (row.fields if row.fields is not None else {})
    if payload is not None and not isinstance(payload, dict):
        raise ValueError(
            f"sync record {row.id!r} holds a non-object payload; the store looks "
            "encrypted while SOTTO_STORE_ENCRYPTION is off (re-arm it and supply the key)"
        )
    return replace(_to_envelope(row), fields=None if payload is None else dict(payload))
