# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The metadata-vs-debug write-path split (tools.md section 7.4).

``MetadataScrubbingAuditLog`` wraps a base :class:`~orchestrator.audit.AuditLog`
and enforces the privacy posture on the write path: metadata by default (argument
values dropped to null), the full validated arguments only when audit debug mode
is on. It is transparent for reads, grants, prune, clear, and export.
"""

from __future__ import annotations

from orchestrator.audit import (
    InMemoryAuditLog,
    MetadataScrubbingAuditLog,
    PermissionGrant,
    ToolInvocation,
)


def _invocation() -> ToolInvocation:
    """Build an invocation carrying real (PII-bearing) argument values."""
    return ToolInvocation(
        tool_name="send_sms",
        risk="high",
        executor="phone",
        status="ok",
        arguments={"to": "+14155550123", "body": "running late"},
        requires_confirmation=True,
        decision="approved",
    )


def test_metadata_mode_drops_argument_values() -> None:
    """With debug off, the persisted record keeps metadata but null arguments."""
    base = InMemoryAuditLog()
    log = MetadataScrubbingAuditLog(base, debug=False)

    stored = log.record_invocation(_invocation())

    assert stored.arguments is None
    got = base.list_invocations().items[0]
    assert got.arguments is None
    # Everything that proves what ran and how it ended is still recorded.
    assert got.tool_name == "send_sms"
    assert got.risk == "high"
    assert got.requires_confirmation is True
    assert got.decision == "approved"
    assert got.status == "ok"


def test_debug_mode_records_argument_values() -> None:
    """With debug on, the full validated arguments are persisted (opt-in PII)."""
    base = InMemoryAuditLog()
    log = MetadataScrubbingAuditLog(base, debug=True)

    log.record_invocation(_invocation())

    got = base.list_invocations().items[0]
    assert got.arguments == {"to": "+14155550123", "body": "running late"}


def test_grants_and_reads_pass_through() -> None:
    """Grants, listing, prune, clear, and export delegate to the base unchanged."""
    base = InMemoryAuditLog()
    log = MetadataScrubbingAuditLog(base, debug=False)

    log.record_grant(PermissionGrant(granted=["sms"], created_at=5.0))
    log.record_invocation(_invocation())

    assert len(log.list_grants().items) == 1
    assert len(log.list_invocations().items) == 1
    assert log.export().grants[0].granted == ["sms"]
    assert log.prune(before=1.0) == 0
    assert log.clear() == 2
    assert base.list_invocations().items == []
    assert base.list_grants().items == []
