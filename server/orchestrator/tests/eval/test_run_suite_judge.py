# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for wiring the LLM judge into run_suite (#379 v2)."""

from __future__ import annotations

from orchestrator.eval.dimensions.single_step import SCORERS
from orchestrator.eval.judge import ScriptedJudge
from orchestrator.eval.runner import run_suite
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import JudgeVerdict, LatencySample


def _surface_factory(content: str):
    class S:
        async def generate(self, request, *, think):
            return SurfaceOutput(
                content=content,
                tool_calls=[],
                latency=LatencySample(first_content_ms=120.0),
                finish_reason="stop",
            )

    return S()


# A judge-scored task whose deterministic gate is judge_only (non-empty reply passes).
_JUDGE_TASK = {
    "task_id": "open_ended",
    "channel": "text",
    "user_message": "Why is the sky blue?",
    "scorer": "judge_only",
    "params": {"judge_rubric": "The reply must explain Rayleigh scattering."},
}

# A HYBRID judge task on a deterministic scorer that we can force to fail.
_HYBRID_TASK = {
    "task_id": "hybrid_fact",
    "channel": "text",
    "user_message": "What is the capital of France?",
    "scorer": "single_fact",
    "params": {"any_of": ["paris"], "judge_rubric": "The reply must be a complete sentence."},
}


def _verdict(passed: bool) -> JudgeVerdict:
    return JudgeVerdict(
        passed=passed,
        score=1.0 if passed else 0.0,
        rationale="scripted",
        judge_model="scripted-judge",
    )


async def test_judge_failure_flips_a_deterministically_passing_draw():
    # judge_only passes on non-empty content; the judge then FAILS, so the combined
    # verdict is a fail and the draw carries the judge verdict.
    assert "judge_only" in SCORERS  # the scorer the override relies on is registered
    judge = ScriptedJudge(_verdict(False))
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("The sky is blue."),
        taskset_override={"single_step": [_JUDGE_TASK]},
        judge=judge,
        keep_draws=True,
    )
    task = report.dimensions[0].tasks[0]
    assert task.stats.rate == 0.0  # judge failed => combined fail
    draw = task.draws[0]
    assert draw.passed is False
    assert draw.judge is not None and draw.judge.passed is False
    assert judge.graded  # the judge was consulted


async def test_deterministic_failure_never_calls_the_judge():
    # single_fact fails (no "paris" in the reply), so the judge must not be consulted
    # and the draw's judge stays None.
    judge = ScriptedJudge(_verdict(True))
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("The capital is London."),
        taskset_override={"single_step": [_HYBRID_TASK]},
        judge=judge,
        keep_draws=True,
    )
    task = report.dimensions[0].tasks[0]
    assert task.stats.rate == 0.0
    draw = task.draws[0]
    assert draw.passed is False
    assert draw.judge is None
    assert judge.graded == []  # the judge was never consulted on a deterministic fail


async def test_no_judge_skips_judge_tasks_with_a_note():
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("The sky is blue."),
        taskset_override={"single_step": [_JUDGE_TASK]},
    )
    tasks = [t for d in report.dimensions for t in d.tasks]
    assert tasks == []  # the only task was judge-scored and no judge was configured
    assert any("judge-scored" in note for note in report.notes)
    assert report.judge_model is None


async def test_no_judge_keeps_a_hybrid_deterministic_gate_but_skips_judge_only():
    # Without a judge, a HYBRID task (a real deterministic scorer plus a judge_rubric)
    # must still run its deterministic gate, while a JUDGE-ONLY task is skipped. This is
    # what keeps a deterministic safety floor from vanishing on the common no-judge path.
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("Paris is the capital of France."),
        taskset_override={"single_step": [_HYBRID_TASK, _JUDGE_TASK]},
    )
    task_ids = {t.task_id for d in report.dimensions for t in d.tasks}
    assert task_ids == {"hybrid_fact"}  # hybrid kept (deterministic), judge-only skipped
    hybrid = next(t for d in report.dimensions for t in d.tasks if t.task_id == "hybrid_fact")
    assert hybrid.stats.rate == 1.0  # its deterministic gate ran and passed
    assert hybrid.judged is False  # no judge graded it
    assert any("judge-scored" in note for note in report.notes)  # the judge-only skip


async def test_report_records_the_judge_model_tag():
    judge = ScriptedJudge(_verdict(True), model_tag="gemma4:31b")
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("The sky scatters blue light."),
        taskset_override={"single_step": [_JUDGE_TASK]},
        judge=judge,
    )
    assert report.judge_model == "gemma4:31b"
    task = report.dimensions[0].tasks[0]
    assert task.stats.rate == 1.0  # deterministic pass AND judge pass
