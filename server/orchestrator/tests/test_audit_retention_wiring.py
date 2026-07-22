# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Wiring for audit retention and privacy into the app (tools.md section 7.4).

Covers the pieces that live in :mod:`orchestrator.main` rather than the store:
building the process audit log honoring the retention posture, the background
retention sweeper, the debug-mode active-state announcement, and the owner-facing
``/v1/audit`` status, export, and clear routes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator import main
from orchestrator.audit import InMemoryAuditLog, MetadataScrubbingAuditLog, PermissionGrant
from orchestrator.audit import ToolInvocation as AuditInvocation
from orchestrator.config import AuditConfig, AuditRetention
from orchestrator.main import _audit_sweep_interval, _audit_sweep_loop, _build_audit_log, app


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def audit_log() -> Iterator[InMemoryAuditLog]:
    """Swap in a fresh in-memory audit log and restore it afterwards."""
    base = InMemoryAuditLog()
    previous = main._audit_log
    main._audit_log = MetadataScrubbingAuditLog(base, debug=False)
    try:
        yield base
    finally:
        main._audit_log = previous


def _invocation(**overrides: object) -> AuditInvocation:
    """Build a representative invocation record for the trail."""
    base = {
        "tool_name": "send_sms",
        "risk": "high",
        "executor": "phone",
        "status": "ok",
        "arguments": {"to": "+1", "body": "hi"},
    }
    base.update(overrides)
    return AuditInvocation(**base)  # type: ignore[arg-type]


def test_build_audit_log_off_when_retention_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retention off means no log is built, so the write path skips the append."""
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "1")
    monkeypatch.setattr(main, "_audit_config", AuditConfig(retention=AuditRetention("off")))
    assert _build_audit_log() is None


def test_build_audit_log_off_when_tools_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """No trail without tool dispatch even if a window is set: nothing to record."""
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "0")
    monkeypatch.setattr(main, "_audit_config", AuditConfig(retention=AuditRetention("indefinite")))
    assert _build_audit_log() is None


def test_build_audit_log_wraps_backend_when_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    """A recording posture builds a metadata-scrubbing wrapper over the backend."""
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "1")
    monkeypatch.setenv("DATABASE_URL", "memory")
    monkeypatch.setattr(
        main, "_audit_config", AuditConfig(retention=AuditRetention("indefinite"), debug=False)
    )
    log = _build_audit_log()
    assert isinstance(log, MetadataScrubbingAuditLog)


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        (30 * 60, 30 * 60),  # short window sweeps at its edge
        (24 * 3600, 3600),  # long window is capped at hourly
        (10, 60),  # sub-minute window is floored at a minute
    ],
)
def test_audit_sweep_interval_clamped(window: float, expected: float) -> None:
    """The sweep cadence is clamped between a minute and an hour."""
    assert _audit_sweep_interval(window) == expected


async def test_audit_sweep_loop_prunes_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sweep loop prunes rows older than the window on each tick."""
    base = InMemoryAuditLog()
    monkeypatch.setattr(main, "_audit_log", MetadataScrubbingAuditLog(base, debug=True))
    monkeypatch.setattr(main.time, "time", lambda: 1000.0)

    base.record_invocation(_invocation(created_at=100.0, invocation_id="old"))
    kept = base.record_invocation(_invocation(created_at=990.0, invocation_id="fresh"))

    # A tiny interval so the single tick fires immediately; cancel after it runs.
    task = asyncio.create_task(_audit_sweep_loop(0.0, window_seconds=100.0))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    remaining = [r.id for r in base.list_invocations().items]
    assert remaining == [kept.id]


async def test_audit_sweep_loop_survives_prune_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A prune failure is logged and the loop keeps running (failure-tolerant)."""

    class _Boom(InMemoryAuditLog):
        def prune(self, before: float) -> int:
            raise RuntimeError("db gone")

    monkeypatch.setattr(main, "_audit_log", _Boom())
    monkeypatch.setattr(main.time, "time", lambda: 10.0)

    with caplog.at_level(logging.WARNING):
        task = asyncio.create_task(_audit_sweep_loop(0.0, window_seconds=1.0))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "audit retention sweep failed" in caplog.text


async def test_audit_status_reports_posture(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, audit_log
) -> None:
    """GET /v1/audit/status reports the retention mode and recording state."""
    monkeypatch.setattr(
        main,
        "_audit_config",
        AuditConfig(retention=AuditRetention("window", window_seconds=3600.0), debug=True),
    )
    body = (await client.get("/v1/audit/status")).json()
    assert body == {
        "retention": "window",
        "window_seconds": 3600.0,
        "debug": True,
        "recording_argument_content": True,
    }


async def test_audit_status_no_pii_claim_without_a_trail(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Debug on but no log built reports recording_argument_content false.

    Debug over a disabled-tools or off-retention deployment records nothing, so the
    active-state surface must not claim the trail is keeping PII.
    """
    monkeypatch.setattr(main, "_audit_log", None)
    monkeypatch.setattr(
        main,
        "_audit_config",
        AuditConfig(retention=AuditRetention("window", window_seconds=3600.0), debug=True),
    )
    body = (await client.get("/v1/audit/status")).json()
    assert body["debug"] is True
    assert body["recording_argument_content"] is False


async def test_audit_export_then_clear(client: httpx.AsyncClient, audit_log) -> None:
    """Export dumps both kinds; clear empties the trail all-or-nothing."""
    audit_log.record_invocation(_invocation(invocation_id="a"))
    audit_log.record_grant(PermissionGrant(granted=["sms"]))

    export = (await client.get("/v1/audit/export")).json()
    assert len(export["invocations"]) == 1
    assert len(export["grants"]) == 1

    cleared = (await client.post("/v1/audit/clear")).json()
    assert cleared == {"cleared": 2}
    assert audit_log.list_invocations().items == []


async def test_audit_export_empty_when_no_log(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With retention off (no log), export is empty and clear is a no-op zero."""
    monkeypatch.setattr(main, "_audit_log", None)
    export = (await client.get("/v1/audit/export")).json()
    assert export == {"invocations": [], "grants": []}
    cleared = (await client.post("/v1/audit/clear")).json()
    assert cleared == {"cleared": 0}
