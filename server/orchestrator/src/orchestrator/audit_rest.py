# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""REST handlers for the audit-trail retention and privacy surface (tools.md 7.4).

The owner-facing controls over the append-only audit trail: read the retention and
privacy posture (so the app can surface the active argument-content-recording
state debug mode is not allowed to keep silent), export the whole trail as a local
dump, and clear it all-or-nothing. There is no per-record read or delete route: the
trail's append-only guarantee permits only these time-bounded, whole-trail
lifetime controls (tools.md section 7.4).

Every request here already passed the sidecar peer gate (only the trusted owner's
devices reach this surface), so there is no additional authorization. The handlers
resolve the process audit log and config lazily from :mod:`orchestrator.main`, so a
test that swaps them is honored and the ``off`` posture (no log) degrades to an
empty export and a zero clear rather than an error.
"""

from __future__ import annotations

from fastapi import APIRouter

from orchestrator.audit import AuditExport
from orchestrator.config import AuditConfig
from orchestrator.schemas import (
    AuditClearOut,
    AuditExportOut,
    AuditGrantOut,
    AuditInvocationOut,
    AuditStatusOut,
)

router = APIRouter(prefix="/v1/audit", tags=["audit"])


def _audit_config() -> AuditConfig:
    """Resolve the process audit configuration lazily from the app module."""
    from orchestrator import main

    return main._audit_config


def _audit_log():  # type: ignore[no-untyped-def]
    """Resolve the process audit log lazily, or None when nothing is recorded."""
    from orchestrator import main

    return main._audit_log


def _empty_export() -> AuditExport:
    """An empty dump, used when retention is off and no log is built."""
    return AuditExport()


@router.get("/status")
def audit_status() -> AuditStatusOut:
    """Report the retention and privacy posture (tools.md section 7.4)."""
    from orchestrator import main

    config = _audit_config()
    return AuditStatusOut(
        retention=config.retention.mode,  # type: ignore[arg-type]
        window_seconds=config.retention.window_seconds,
        debug=config.debug,
        # The live state, not just config intent: argument content is only actually
        # kept when a trail is built (tools enabled, retention on), so debug over a
        # no-log deployment reports false rather than a phantom PII warning.
        recording_argument_content=main._recording_argument_content(),
    )


@router.get("/export")
def audit_export() -> AuditExportOut:
    """Dump the whole trail as a local export before clearing (tools.md 7.4)."""
    log = _audit_log()
    dump = log.export() if log is not None else _empty_export()
    return AuditExportOut(
        invocations=[
            AuditInvocationOut(
                id=r.id,
                chat_id=r.chat_id,
                turn_id=r.turn_id,
                invocation_id=r.invocation_id,
                tool_name=r.tool_name,
                risk=r.risk,
                executor=r.executor,
                arguments=r.arguments,
                requires_confirmation=r.requires_confirmation,
                decision=r.decision,
                status=r.status,
                error_code=r.error_code,
                peer_id=r.peer_id,
                reused=r.reused,
                source=r.source,
                created_at=r.created_at,
            )
            for r in dump.invocations
        ],
        grants=[
            AuditGrantOut(
                id=g.id,
                peer_id=g.peer_id,
                granted=g.granted,
                shizuku=g.shizuku,
                created_at=g.created_at,
            )
            for g in dump.grants
        ],
    )


@router.post("/clear")
def audit_clear() -> AuditClearOut:
    """Clear the whole trail, all-or-nothing (tools.md section 7.4)."""
    log = _audit_log()
    cleared = log.clear() if log is not None else 0
    return AuditClearOut(cleared=cleared)
