# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The tool-invocation and permission-grant audit trail.

Issue #49 (epic #7): "every invocation is auditable." The orchestrator is the
trust anchor and the one place that dispatches tool calls (docs/specs/tools.md
section 0.3), so it owns the canonical, append-only audit trail. This module
defines the persistence contract for that trail plus the in-memory
implementation used for development and fast tests; the SQL-backed
implementation lives in :mod:`orchestrator.sql_audit`. Both satisfy the same
:class:`AuditLog` interface, mirroring the ``ChatStore`` split in
:mod:`orchestrator.store`.

The trail has two record kinds:

- A :class:`ToolInvocation` per tool call the orchestrator dispatches, capturing
  the tool, its validated arguments, the resolved risk tier, whether a
  confirmation was required, the human's decision, and the terminal result
  status (docs/specs/tools.md sections 3 and 5). This is the "audit of tool
  invocations" half.
- A :class:`PermissionGrant` per ``caps.report`` snapshot the phone sends, so the
  set of granted capabilities and the Shizuku state are auditable over time
  (docs/specs/tools.md section 4.3). This is the "granted permissions" half.

The log is append-only. There is no update or delete path: a recorded entry is
immutable, which is what makes it a trustworthy audit trail. The write-path
wiring into the tool-dispatch loop and the control-stream handler lands with
those slices; this module is the persistence foundation they record into.
"""

from __future__ import annotations

import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from orchestrator.store import (
    UNSET,
    ChatId,
    Page,
    _paginate,
    _Unset,
)


@dataclass(slots=True)
class ToolInvocation:
    """One audited tool invocation.

    Fields other than the identity trio (``id``, ``created_at``) are supplied by
    the caller from the model tool call and the resolved policy; the store
    assigns ``id`` (if unset) and leaves ``created_at`` at its record time.

    Arguments:
        tool_name: The registry ``name`` of the invoked tool.
        risk: The resolved risk tier ("low", "medium", or "high"), or "unknown"
            for a call to a tool absent from the turn's callable set, which is
            refused before its real tier can be resolved.
        executor: Where the tool ran, "phone" or "mac", or "unknown" for a call to
            a tool absent from the turn's callable set (never dispatched).
        status: The terminal result status ("ok", "denied", "error",
            "unavailable", or "timeout") from docs/specs/tools.md section 3.6.
        arguments: The arguments the model supplied, validated against the tool's
            closed descriptor schema before dispatch. A call whose arguments fail
            validation is recorded with status "error" and is never dispatched, so
            a recorded "ok"/"denied"/"timeout" row always carries valid arguments.
        requires_confirmation: Whether the call required human confirmation.
        decision: The human's confirmation decision ("approved" or "denied"), or
            None when no confirmation was required.
        error_code: The error code on a non-ok status, or None.
        chat_id: The owning chat, or None for a chatless invocation.
        turn_id: The agent turn this invocation belonged to, or None.
        invocation_id: The model ``tool_calls[].id`` correlating the call, or None.
        peer_id: The verified iroh peer NodeId that drove the turn, or None.
        id: Unique record identifier, assigned by the store on record.
        created_at: Unix timestamp (seconds) when the invocation was recorded.
    """

    tool_name: str
    risk: str
    executor: str
    status: str
    arguments: dict[str, object] = field(default_factory=dict)
    requires_confirmation: bool = False
    decision: str | None = None
    error_code: str | None = None
    chat_id: ChatId | None = None
    turn_id: str | None = None
    invocation_id: str | None = None
    peer_id: str | None = None
    id: str = ""
    created_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class PermissionGrant:
    """One audited ``caps.report`` snapshot of granted capabilities.

    A snapshot records the full set of capabilities the phone reported as granted
    at one moment, so the trail is the sequence of capability states over time
    rather than an inferred diff.

    Arguments:
        granted: The capability keys the phone reported as granted.
        shizuku: Whether the Shizuku bridge was authorized at report time.
        peer_id: The reporting iroh peer NodeId, or None.
        id: Unique record identifier, assigned by the store on record.
        created_at: Unix timestamp (seconds) when the snapshot was recorded.
    """

    granted: list[str] = field(default_factory=list)
    shizuku: bool = False
    peer_id: str | None = None
    id: str = ""
    created_at: float = field(default_factory=time.time)


class AuditLog(ABC):
    """Abstract interface for the append-only tool and permission audit trail."""

    @abstractmethod
    def record_invocation(self, record: ToolInvocation) -> ToolInvocation:
        """Append a tool-invocation record.

        Assigns ``id`` if unset and persists the record, which is thereafter
        immutable.

        Arguments:
            record: The invocation to record.

        Returns:
            The stored record, with ``id`` populated.
        """

    @abstractmethod
    def list_invocations(
        self,
        chat_id: ChatId | None | _Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[ToolInvocation]:
        """List invocations, newest first, with an optional chat filter.

        Arguments:
            chat_id: UNSET for all invocations, None for chatless ones only, or a
                chat id to scope to that chat.
            limit: Maximum number of records to return.
            cursor: Opaque cursor from a previous page, or None for the first.

        Returns:
            A page of records ordered by created_at then id, both descending.
        """

    @abstractmethod
    def record_grant(self, record: PermissionGrant) -> PermissionGrant:
        """Append a permission-grant snapshot.

        Arguments:
            record: The capability snapshot to record.

        Returns:
            The stored record, with ``id`` populated.
        """

    @abstractmethod
    def list_grants(self, limit: int = 50, cursor: str | None = None) -> Page[PermissionGrant]:
        """List permission-grant snapshots, newest first.

        Arguments:
            limit: Maximum number of records to return.
            cursor: Opaque cursor from a previous page, or None for the first.

        Returns:
            A page of snapshots ordered by created_at then id, both descending.
        """


class InMemoryAuditLog(AuditLog):
    """In-memory implementation of AuditLog for development and tests."""

    def __init__(self) -> None:
        """Initialize empty invocation and grant tables."""
        self._invocations: list[ToolInvocation] = []
        self._grants: list[PermissionGrant] = []

    def record_invocation(self, record: ToolInvocation) -> ToolInvocation:
        """Append a tool-invocation record. See AuditLog.record_invocation."""
        if not record.id:
            record.id = str(uuid.uuid4())
        # Snapshot the mutable arguments so a later caller mutation cannot rewrite
        # the append-only row, matching the SQL backend which copies on insert.
        record.arguments = dict(record.arguments)
        self._invocations.append(record)
        return record

    def list_invocations(
        self,
        chat_id: ChatId | None | _Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[ToolInvocation]:
        """List invocations newest first. See AuditLog.list_invocations."""
        rows = self._invocations
        if not isinstance(chat_id, _Unset):
            rows = [r for r in rows if r.chat_id == chat_id]
        rows = sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)
        return _paginate(rows, lambda r: (r.created_at, r.id), limit, cursor, descending=True)

    def record_grant(self, record: PermissionGrant) -> PermissionGrant:
        """Append a permission-grant snapshot. See AuditLog.record_grant."""
        if not record.id:
            record.id = str(uuid.uuid4())
        # Snapshot the mutable capability list, as the SQL backend does on insert.
        record.granted = list(record.granted)
        self._grants.append(record)
        return record

    def list_grants(self, limit: int = 50, cursor: str | None = None) -> Page[PermissionGrant]:
        """List permission-grant snapshots newest first. See AuditLog.list_grants."""
        rows = sorted(self._grants, key=lambda g: (g.created_at, g.id), reverse=True)
        return _paginate(rows, lambda g: (g.created_at, g.id), limit, cursor, descending=True)
