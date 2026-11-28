# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""SQLAlchemy-backed AuditLog and its store-selection factory.

``SqlAuditLog`` implements the :class:`~orchestrator.audit.AuditLog` contract on
top of the ``tool_invocations`` and ``permission_grants`` tables in
:mod:`orchestrator.models`. Like :class:`~orchestrator.sql_store.SqlChatStore` it
is the native SQLite store and, pointed at a Postgres URL, the container store:
one class, one schema, one set of Alembic migrations.

The log is append-only, so there is only an insert path and two newest-first list
queries; the opaque-cursor pagination and the ``limit + 1`` over-fetch trimming
are shared with the chat store (:func:`~orchestrator.sql_store._apply_cursor`,
:func:`~orchestrator.sql_store._page`).

:func:`build_audit_log` mirrors :func:`~orchestrator.sql_store.build_store`: the
literal ``memory`` yields the in-memory log, a ``sqlite`` or ``postgresql`` URL
yields a migrated ``SqlAuditLog``, and any other scheme is a startup error.
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from orchestrator.audit import (
    AuditExport,
    AuditLog,
    InMemoryAuditLog,
    PermissionGrant,
    ToolInvocation,
)
from orchestrator.db import make_engine, resolve_database_url, run_migrations, to_sync_url
from orchestrator.models import PermissionGrant as PermissionGrantRow
from orchestrator.models import ToolInvocation as ToolInvocationRow
from orchestrator.sql_store import _apply_cursor, _page
from orchestrator.store import UNSET, ChatId, Page, Unset

# Database backends the SqlAuditLog supports, keyed by the URL scheme prefix. The
# same set the chat store accepts; the audit tables share the one schema.
_SUPPORTED_SCHEMES = frozenset({"sqlite", "postgresql"})


class SqlAuditLog(AuditLog):
    """A durable AuditLog backed by SQLAlchemy (SQLite or Postgres)."""

    def __init__(self, db_url: str) -> None:
        """Open the audit log against a synchronous database URL.

        Arguments:
            db_url: A SQLAlchemy URL. Async drivers are normalized to sync.
        """
        self._engine = make_engine(to_sync_url(db_url))
        self._session_factory = sessionmaker(bind=self._engine)

    def close(self) -> None:
        """Dispose the engine, releasing the database connections (issue #312)."""
        self._engine.dispose()

    def record_invocation(self, record: ToolInvocation) -> ToolInvocation:
        """Append a tool-invocation record. See AuditLog.record_invocation."""
        if not record.id:
            record.id = str(uuid.uuid4())
        with self._session_factory.begin() as session:
            session.add(
                ToolInvocationRow(
                    id=record.id,
                    chat_id=record.chat_id,
                    turn_id=record.turn_id,
                    invocation_id=record.invocation_id,
                    tool_name=record.tool_name,
                    risk=record.risk,
                    executor=record.executor,
                    arguments=(dict(record.arguments) if record.arguments is not None else None),
                    requires_confirmation=record.requires_confirmation,
                    decision=record.decision,
                    status=record.status,
                    error_code=record.error_code,
                    peer_id=record.peer_id,
                    reused=record.reused,
                    source=record.source,
                    created_at=record.created_at,
                )
            )
        return record

    def list_invocations(
        self,
        chat_id: ChatId | None | Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[ToolInvocation]:
        """List invocations newest first. See AuditLog.list_invocations."""
        stmt = select(ToolInvocationRow).order_by(
            ToolInvocationRow.created_at.desc(), ToolInvocationRow.id.desc()
        )
        if not isinstance(chat_id, Unset):
            stmt = stmt.where(ToolInvocationRow.chat_id == chat_id)
        stmt = _apply_cursor(stmt, ToolInvocationRow, cursor, descending=True)
        with self._session_factory() as session:
            rows = session.execute(stmt.limit(limit + 1)).scalars().all()
        return _page([_to_invocation(r) for r in rows], limit)

    def record_grant(self, record: PermissionGrant) -> PermissionGrant:
        """Append a permission-grant snapshot. See AuditLog.record_grant."""
        if not record.id:
            record.id = str(uuid.uuid4())
        with self._session_factory.begin() as session:
            session.add(
                PermissionGrantRow(
                    id=record.id,
                    peer_id=record.peer_id,
                    granted=list(record.granted),
                    shizuku=record.shizuku,
                    created_at=record.created_at,
                )
            )
        return record

    def list_grants(self, limit: int = 50, cursor: str | None = None) -> Page[PermissionGrant]:
        """List permission-grant snapshots newest first. See AuditLog.list_grants."""
        stmt = select(PermissionGrantRow).order_by(
            PermissionGrantRow.created_at.desc(), PermissionGrantRow.id.desc()
        )
        stmt = _apply_cursor(stmt, PermissionGrantRow, cursor, descending=True)
        with self._session_factory() as session:
            rows = session.execute(stmt.limit(limit + 1)).scalars().all()
        return _page([_to_grant(r) for r in rows], limit)

    def prune(self, before: float) -> int:
        """Delete records recorded before a cutoff. See AuditLog.prune."""
        with self._session_factory.begin() as session:
            invocations = session.execute(
                delete(ToolInvocationRow).where(ToolInvocationRow.created_at < before)
            ).rowcount
            grants = session.execute(
                delete(PermissionGrantRow).where(PermissionGrantRow.created_at < before)
            ).rowcount
        return int(invocations or 0) + int(grants or 0)

    def clear(self) -> int:
        """Empty the whole trail. See AuditLog.clear."""
        with self._session_factory.begin() as session:
            invocations = session.execute(delete(ToolInvocationRow)).rowcount
            grants = session.execute(delete(PermissionGrantRow)).rowcount
        return int(invocations or 0) + int(grants or 0)

    def export(self) -> AuditExport:
        """Dump the entire trail, each kind newest first. See AuditLog.export."""
        invocation_stmt = select(ToolInvocationRow).order_by(
            ToolInvocationRow.created_at.desc(), ToolInvocationRow.id.desc()
        )
        grant_stmt = select(PermissionGrantRow).order_by(
            PermissionGrantRow.created_at.desc(), PermissionGrantRow.id.desc()
        )
        with self._session_factory() as session:
            invocations = session.execute(invocation_stmt).scalars().all()
            grants = session.execute(grant_stmt).scalars().all()
        return AuditExport(
            invocations=[_to_invocation(r) for r in invocations],
            grants=[_to_grant(r) for r in grants],
        )


def _to_invocation(row: ToolInvocationRow) -> ToolInvocation:
    """Map a tool-invocation row to its dataclass."""
    return ToolInvocation(
        tool_name=row.tool_name,
        risk=row.risk,
        executor=row.executor,
        status=row.status,
        arguments=(dict(row.arguments) if row.arguments is not None else None),
        requires_confirmation=row.requires_confirmation,
        decision=row.decision,
        error_code=row.error_code,
        chat_id=row.chat_id,
        turn_id=row.turn_id,
        invocation_id=row.invocation_id,
        peer_id=row.peer_id,
        reused=row.reused,
        source=row.source,
        id=row.id,
        created_at=row.created_at,
    )


def _to_grant(row: PermissionGrantRow) -> PermissionGrant:
    """Map a permission-grant row to its dataclass."""
    return PermissionGrant(
        granted=list(row.granted or []),
        shizuku=row.shizuku,
        peer_id=row.peer_id,
        id=row.id,
        created_at=row.created_at,
    )


def build_audit_log(db_url: str | None = None) -> AuditLog:
    """Select and build the process-wide AuditLog from a database URL.

    Mirrors :func:`~orchestrator.sql_store.build_store`: the literal ``memory``
    yields an :class:`~orchestrator.audit.InMemoryAuditLog`, a ``sqlite`` or
    ``postgresql`` URL yields a :class:`SqlAuditLog` after applying the Alembic
    schema (the audit tables share the one migration chain), and any other scheme
    is a startup error rather than a late connection failure. When ``db_url`` is
    None it is resolved from the environment.

    Arguments:
        db_url: A SQLAlchemy URL, the literal ``memory``, or None to resolve from
            the environment.

    Returns:
        The selected, ready-to-use AuditLog.

    Raises:
        ValueError: If the URL scheme is neither ``sqlite`` nor ``postgresql``
            (nor the literal ``memory``).
    """
    url = db_url if db_url is not None else resolve_database_url()
    if url == "memory":
        return InMemoryAuditLog()
    scheme = url.partition("+")[0].partition("://")[0]
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"unsupported DATABASE_URL scheme: {scheme!r}; expected one of "
            "'sqlite', 'postgresql', or the literal 'memory'"
        )
    sync_url = to_sync_url(url)
    run_migrations(sync_url)
    return SqlAuditLog(sync_url)
