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

The log is append-only, reconciled with retention as tools.md section 7.4
specifies: there is no *update* path and no *selective* delete, so a recorded
entry cannot be altered or cherry-removed to hide an event. The only lifetime
controls are all-or-nothing over time, a retention :meth:`~AuditLog.prune` that
expires everything past the window and an owner-initiated :meth:`~AuditLog.clear`
that empties the whole trail (with :meth:`~AuditLog.export` to dump it first), so
within its window every record stays immutable. The write-path wiring into the
tool-dispatch loop and the control-stream handler lands with those slices; this
module is the persistence foundation they record into.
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
    Unset,
    _paginate,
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
            closed descriptor schema before dispatch, or None when only metadata is
            retained. Null is the default posture (tools.md section 7.4): the trail
            records argument *values* only under audit debug mode, since for a
            messaging tool an argument is the number and the message body. A call
            whose arguments fail validation is recorded with status "error" and is
            never dispatched, so a recorded "ok"/"denied"/"timeout" row that
            carries arguments always carries valid ones.
        requires_confirmation: Whether the call required human confirmation.
        decision: The human's confirmation decision ("approved" or "denied"), or
            None when no confirmation was required.
        error_code: The error code on a non-ok status, or None.
        chat_id: The owning chat, or None for a chatless invocation.
        turn_id: The agent turn this invocation belonged to, or None.
        invocation_id: The model ``tool_calls[].id`` correlating the call, or None.
        peer_id: The verified iroh peer NodeId that drove the turn, or None.
        reused: True when the call's result was reused from an earlier run of the
            same turn (a retry, api.md 7.7) and the tool was not dispatched again.
            The row records the call the model made, not a second execution, so
            anything counting executions skips it.
        source: Who dispatched the call: ``mac`` for the orchestrator (the default),
            ``phone`` for an invocation the phone ran itself and reported through
            ``POST /v1/local-turns``. The trail's promise that the orchestrator is
            the one place that dispatches holds for ``mac`` rows only.
        id: Unique record identifier, assigned by the store on record.
        created_at: Unix timestamp (seconds) when the invocation was recorded.
    """

    tool_name: str
    risk: str
    executor: str
    status: str
    arguments: dict[str, object] | None = None
    requires_confirmation: bool = False
    decision: str | None = None
    error_code: str | None = None
    chat_id: ChatId | None = None
    turn_id: str | None = None
    invocation_id: str | None = None
    peer_id: str | None = None
    reused: bool = False
    source: str = "mac"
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


@dataclass(slots=True)
class AuditExport:
    """A complete local dump of the audit trail (tools.md section 7.4).

    The owner can export the whole trail before clearing it. Both record kinds are
    included, newest first, so the dump is a faithful snapshot of everything the
    trail held at export time.

    Arguments:
        invocations: Every tool-invocation record, newest first.
        grants: Every permission-grant snapshot, newest first.
    """

    invocations: list[ToolInvocation] = field(default_factory=list)
    grants: list[PermissionGrant] = field(default_factory=list)


class AuditLog(ABC):
    """Abstract interface for the append-only tool and permission audit trail."""

    def close(self) -> None:  # noqa: B027 - an intentional optional no-op hook, not abstract
        """Release the log's backing resources (issue #312).

        A no-op by default; the SQL-backed log overrides this to dispose its
        engine so a panic lock can release the database file for the encrypted
        volume to unmount. A wrapping log delegates to the log it wraps.
        """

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
        chat_id: ChatId | None | Unset = UNSET,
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

    @abstractmethod
    def prune(self, before: float) -> int:
        """Delete every record recorded before a cutoff, across both kinds.

        The retention sweeper's primitive (tools.md section 7.4): it expires the
        whole tail past the window in one all-or-nothing pass, never a selective
        delete of a chosen record. Both invocation and grant records follow the
        same window.

        Arguments:
            before: The cutoff in Unix seconds; records with ``created_at`` strictly
                less than this are removed.

        Returns:
            The total number of records deleted.
        """

    @abstractmethod
    def clear(self) -> int:
        """Empty the whole trail (tools.md section 7.4).

        The owner-initiated clear: all-or-nothing, both record kinds, with no path
        to delete an individual record. Pair with :meth:`export` to dump the trail
        first.

        Returns:
            The total number of records deleted.
        """

    @abstractmethod
    def export(self) -> AuditExport:
        """Dump the entire trail as a local export (tools.md section 7.4).

        Returns:
            Every invocation and grant record, each newest first.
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
        # the append-only row, matching the SQL backend which copies on insert. None
        # (metadata-only, tools.md 7.4) is preserved as null, distinct from an empty
        # argument object.
        record.arguments = dict(record.arguments) if record.arguments is not None else None
        self._invocations.append(record)
        return record

    def list_invocations(
        self,
        chat_id: ChatId | None | Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[ToolInvocation]:
        """List invocations newest first. See AuditLog.list_invocations."""
        rows = self._invocations
        if not isinstance(chat_id, Unset):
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

    def prune(self, before: float) -> int:
        """Delete records recorded before a cutoff. See AuditLog.prune."""
        kept_invocations = [r for r in self._invocations if r.created_at >= before]
        kept_grants = [g for g in self._grants if g.created_at >= before]
        removed = (len(self._invocations) - len(kept_invocations)) + (
            len(self._grants) - len(kept_grants)
        )
        self._invocations = kept_invocations
        self._grants = kept_grants
        return removed

    def clear(self) -> int:
        """Empty the whole trail. See AuditLog.clear."""
        removed = len(self._invocations) + len(self._grants)
        self._invocations = []
        self._grants = []
        return removed

    def export(self) -> AuditExport:
        """Dump the entire trail, each kind newest first. See AuditLog.export."""
        return AuditExport(
            invocations=self.list_invocations(limit=len(self._invocations) or 1).items,
            grants=self.list_grants(limit=len(self._grants) or 1).items,
        )


class MetadataScrubbingAuditLog(AuditLog):
    """Wraps an AuditLog to enforce the metadata-vs-debug privacy split.

    tools.md section 7.4 makes metadata the default posture: an invocation record
    keeps everything that proves what ran and how it ended, but the argument
    *values* (for a messaging tool, the number and the message body) are dropped to
    null unless the deployment has turned audit debug mode on. This wrapper applies
    that decision at the one write point, so the underlying store stays a pure
    persistence contract and every read, grant, prune, clear, and export passes
    straight through.

    Arguments:
        base: The backing audit log the scrubbed records are written to and every
            other call is delegated to.
        debug: When True, argument values are recorded as supplied (opt-in PII);
            when False, they are scrubbed to null on the way in.
    """

    def __init__(self, base: AuditLog, *, debug: bool) -> None:
        """Wrap ``base``, scrubbing argument values unless ``debug`` is set."""
        self._base = base
        self._debug = debug

    def close(self) -> None:
        """Delegate the resource release to the wrapped log (issue #312)."""
        self._base.close()

    def record_invocation(self, record: ToolInvocation) -> ToolInvocation:
        """Scrub argument values unless debug is on, then delegate the append."""
        if not self._debug:
            record.arguments = None
        return self._base.record_invocation(record)

    def list_invocations(
        self,
        chat_id: ChatId | None | Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[ToolInvocation]:
        """Delegate the invocation listing to the base log."""
        return self._base.list_invocations(chat_id, limit, cursor)

    def record_grant(self, record: PermissionGrant) -> PermissionGrant:
        """Delegate the grant append to the base log (grants carry no arguments)."""
        return self._base.record_grant(record)

    def list_grants(self, limit: int = 50, cursor: str | None = None) -> Page[PermissionGrant]:
        """Delegate the grant listing to the base log."""
        return self._base.list_grants(limit, cursor)

    def prune(self, before: float) -> int:
        """Delegate the retention prune to the base log."""
        return self._base.prune(before)

    def clear(self) -> int:
        """Delegate the owner clear to the base log."""
        return self._base.clear()

    def export(self) -> AuditExport:
        """Delegate the export dump to the base log."""
        return self._base.export()
