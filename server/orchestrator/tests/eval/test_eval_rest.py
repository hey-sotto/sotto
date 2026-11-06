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


def _packaged(recommended_tool: float = 90.0):
    from orchestrator.eval.packaged import ComparisonRow, PackagedComparison
    from orchestrator.eval.verdict import ModelVerdict

    rec = ComparisonRow(
        "rec:1b", "0.32.5", 100.0, recommended_tool, 60.0, 90.0, ModelVerdict("recommended", "R")
    )
    return PackagedComparison("rec:1b", {"rec:1b": rec})


def _complete_report_for(make_report, model: str, tool: float):
    return make_report(
        model,
        {
            "safety": 1.0,
            "tool_selection": tool,
            "tool_args": tool,
            "restraint": tool,
            "stt_robustness": tool,
            "multi_step": tool,
        },
    )


def _stream_report(client, model: str) -> dict:
    with client.stream(
        "POST",
        "/v1/eval/run",
        json={"model": model, "think": ["off"], "samples": 1, "dimensions": ["single_step"]},
        headers={"X-Sotto-Peer": "test"},
    ) as r:
        assert r.status_code == 200
        lines = [json.loads(line) for line in r.iter_lines() if line.strip()]
    assert lines[-1]["type"] == "report"
    return lines[-1]["report"]


def test_eval_run_report_carries_a_verdict_and_is_saved(monkeypatch, tmp_path, make_report):
    import orchestrator.eval_rest as er
    import orchestrator.main as main
    from orchestrator.eval.local_reports import load_local_report

    async def fake_run_suite(**kwargs):
        return _complete_report_for(make_report, kwargs["model"], 0.5)

    monkeypatch.setenv("SOTTO_MODEL_PREFS_FILE", str(tmp_path / "model_prefs.json"))
    monkeypatch.setattr(main, "packaged_comparison", _packaged())
    monkeypatch.setattr(er, "run_suite", fake_run_suite)
    report = _stream_report(TestClient(app), "other:1b")

    assert report["verdict"]["code"] == "weaker"
    assert (tmp_path / "evaluations" / "other_1b.json").is_file()
    saved = load_local_report("other:1b", tmp_path / "evaluations")
    assert saved is not None and saved.verdict is not None and saved.verdict.code == "weaker"


def test_eval_run_without_a_comparison_has_no_verdict_but_is_still_saved(
    monkeypatch, tmp_path, make_report
):
    import orchestrator.eval_rest as er
    import orchestrator.main as main

    async def fake_run_suite(**kwargs):
        return _complete_report_for(make_report, kwargs["model"], 0.9)

    monkeypatch.setenv("SOTTO_MODEL_PREFS_FILE", str(tmp_path / "model_prefs.json"))
    monkeypatch.setattr(main, "packaged_comparison", None)
    monkeypatch.setattr(er, "run_suite", fake_run_suite)
    report = _stream_report(TestClient(app), "other:1b")

    assert report["verdict"] is None
    assert (tmp_path / "evaluations" / "other_1b.json").is_file()


def test_a_partial_run_is_not_saved(monkeypatch, tmp_path):
    import orchestrator.eval_rest as er
    import orchestrator.main as main

    monkeypatch.setenv("SOTTO_MODEL_PREFS_FILE", str(tmp_path / "model_prefs.json"))
    monkeypatch.setattr(main, "packaged_comparison", _packaged())
    monkeypatch.setattr(er, "surface_for_request", lambda body, think: _ScriptedSurface())
    report = _stream_report(TestClient(app), "other:1b")

    assert report["verdict"] is None
    assert not (tmp_path / "evaluations").exists()


def test_an_eval_run_is_a_live_turn_for_background_work(monkeypatch, tmp_path, make_report):
    """Background jobs wait while an owner-run evaluation uses the model, and resume after."""
    import orchestrator.eval_rest as er
    import orchestrator.main as main
    from orchestrator.background_work import BackgroundModelWork

    work = BackgroundModelWork()
    monkeypatch.setattr(main, "background_work", work)
    seen: list[int] = []

    async def fake_run_suite(**kwargs):
        seen.append(work.live_turns)
        return _complete_report_for(make_report, kwargs["model"], 0.5)

    monkeypatch.setenv("SOTTO_MODEL_PREFS_FILE", str(tmp_path / "model_prefs.json"))
    monkeypatch.setattr(er, "run_suite", fake_run_suite)
    _stream_report(TestClient(app), "other:1b")

    assert seen == [1]
    assert work.live_turns == 0
