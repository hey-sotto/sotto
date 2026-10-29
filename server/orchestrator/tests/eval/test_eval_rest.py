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


def test_eval_run_request_accepts_a_judge_model():
    # The request model tolerates the optional judge_model key (the live judge path
    # is gpu; here we assert only that the field parses and defaults to None).
    from orchestrator.eval_rest import EvalRunRequest

    assert EvalRunRequest(model="m").judge_model is None
    assert EvalRunRequest(model="m", judge_model="gemma4:31b").judge_model == "gemma4:31b"


def test_eval_run_rejects_self_preference_judge_with_a_clean_400():
    # A judge model equal to the model under test must fail fast as a 400 in the
    # handler, not hang the stream (the worker would raise before its end sentinel).
    client = TestClient(app)
    r = client.post(
        "/v1/eval/run",
        json={"model": "gemma4:26b", "judge_model": "gemma4:26b", "dimensions": ["single_step"]},
        headers={"X-Sotto-Peer": "test"},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "judge_self_preference"


def test_eval_run_streams_progress_then_report(monkeypatch):
    import orchestrator.eval_rest as er

    monkeypatch.setattr(er, "surface_for_request", lambda body, think: _ScriptedSurface())
    client = TestClient(app)
    with client.stream(
        "POST",
        "/v1/eval/run",
        json={
            "model": "m",
            "think": ["off"],
            "samples": 1,
            "dimensions": ["single_step"],
        },
        headers={"X-Sotto-Peer": "test"},
    ) as r:
        assert r.status_code == 200
        lines = [json.loads(line) for line in r.iter_lines() if line.strip()]
    progress = [line for line in lines if line.get("type") == "progress"]
    assert progress
    assert set(progress[0]["cell"]) == {"dimension", "task_id", "think"}
    assert lines[-1]["type"] == "report"
    report = lines[-1]["report"]
    assert report["model_tag"] == "m"
    assert report["verdict"] is None
    assert {"role_under_test", "tiers_run", "verdicts"}.isdisjoint(report)
    assert all("tier" not in t for d in report["dimensions"] for t in d["tasks"])


def test_eval_run_releases_guard_after_completion(monkeypatch):
    """A completed run must free the guard so the next request is served.

    Runs one real streamed request to completion (against the scripted surface, no
    live model), then makes a second request and asserts it succeeds rather than
    409ing, which would mean the guard task from the first run was never seen done.
    """
    import orchestrator.eval_rest as er

    monkeypatch.setattr(er, "surface_for_request", lambda body, think: _ScriptedSurface())
    client = TestClient(app)
    body = {
        "model": "m",
        "think": ["off"],
        "samples": 1,
        "dimensions": ["single_step"],
    }

    with client.stream("POST", "/v1/eval/run", json=body, headers={"X-Sotto-Peer": "test"}) as r:
        assert r.status_code == 200
        lines = [json.loads(line) for line in r.iter_lines() if line.strip()]
    assert lines[-1]["type"] == "report"

    r2 = client.post("/v1/eval/run", json=body, headers={"X-Sotto-Peer": "test"})
    assert r2.status_code == 200


class _FakeTask:
    """A stand-in for the running worker task, controlling only its done() state."""

    def __init__(self, *, done: bool):
        self._done = done

    def done(self) -> bool:
        return self._done


def test_eval_run_rejects_concurrent_run(monkeypatch):
    import orchestrator.eval_rest as er

    # Simulate a run already in progress by holding the guard task, not yet done.
    monkeypatch.setattr(er, "_eval_task", _FakeTask(done=False))
    client = TestClient(app)
    r = client.post(
        "/v1/eval/run",
        json={"model": "m", "dimensions": ["single_step"], "samples": 1},
        headers={"X-Sotto-Peer": "test"},
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "eval_in_progress"


def test_eval_run_not_wedged_by_a_finished_guard_task(monkeypatch):
    """A stale-but-done guard task must never block a new run (the self-healing guard).

    If a prior run's stream was dropped before its cleanup ran, the guard could only
    ever hold a task that is already done(); a done task must be treated as no run in
    progress, so the endpoint keeps serving rather than 409ing forever.
    """
    import orchestrator.eval_rest as er

    monkeypatch.setattr(er, "surface_for_request", lambda body, think: _ScriptedSurface())
    monkeypatch.setattr(er, "_eval_task", _FakeTask(done=True))
    client = TestClient(app)
    with client.stream(
        "POST",
        "/v1/eval/run",
        json={"model": "m", "dimensions": ["single_step"], "samples": 1},
        headers={"X-Sotto-Peer": "test"},
    ) as r:
        assert r.status_code == 200
        lines = [json.loads(line) for line in r.iter_lines() if line.strip()]
    assert lines[-1]["type"] == "report"


def test_eval_request_has_no_tiers():
    from orchestrator.eval_rest import EvalRunRequest

    assert "tiers" not in EvalRunRequest.model_fields
