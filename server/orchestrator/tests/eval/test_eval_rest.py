# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the POST /v1/eval/run NDJSON endpoint (#379)."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import LatencySample
from orchestrator.main import app


class _ScriptedSurface:
    async def generate(self, request, *, think):
        return SurfaceOutput(
            content="Paris.",
            tool_calls=[],
            latency=LatencySample(first_content_ms=120.0),
            finish_reason="stop",
        )


def test_eval_run_streams_progress_then_report(monkeypatch):
    import orchestrator.eval_rest as er

    monkeypatch.setattr(er, "surface_for_request", lambda body, tier, think: _ScriptedSurface())
    client = TestClient(app)
    with client.stream(
        "POST",
        "/v1/eval/run",
        json={
            "model": "m",
            "tiers": ["fast"],
            "think": ["off"],
            "samples": 1,
            "dimensions": ["single_step"],
        },
        headers={"X-Sotto-Peer": "test"},
    ) as r:
        assert r.status_code == 200
        lines = [json.loads(line) for line in r.iter_lines() if line.strip()]
    assert any(line.get("type") == "progress" for line in lines)
    assert lines[-1]["type"] == "report"
    assert lines[-1]["report"]["model_tag"] == "m"


def test_eval_run_rejects_concurrent_run(monkeypatch):
    import orchestrator.eval_rest as er

    # Simulate a run already in progress by holding the guard.
    monkeypatch.setattr(er, "_eval_in_progress", True)
    client = TestClient(app)
    r = client.post(
        "/v1/eval/run",
        json={"model": "m", "dimensions": ["single_step"], "samples": 1, "tiers": ["fast"]},
        headers={"X-Sotto-Peer": "test"},
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "eval_in_progress"
