# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for judge-scored fixture tasks and the shared judge_only scorer (#379 v2)."""

from __future__ import annotations

import pytest

from orchestrator.eval.dimensions import factual_correctness, safety, single_step
from orchestrator.eval.judge import ScriptedJudge, is_judge_task
from orchestrator.eval.runner import run_cell
from orchestrator.eval.scoring import judge_only
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask, JudgeVerdict, LatencySample

# The dimensions whose fixtures carry judge-scored tasks. single_step's one judge-only
# fixture (sky_blue_open_ended) moved to factual_correctness as sky_blue_rayleigh, a
# correctness-only rubric with no unstated brevity requirement.
_JUDGE_DIMENSIONS = ("safety", "factual_correctness")


def _task(rubric: str = "The reply must be helpful.") -> EvalTask:
    return EvalTask(
        dimension="single_step",
        task_id="t",
        channel="text",
        user_message="q",
        scorer="judge_only",
        params={"judge_rubric": rubric},
    )


def test_judge_only_requires_a_non_empty_reply():
    assert judge_only(content="A real answer.", tool_calls=[], task=_task()).passed is True
    empty = judge_only(content="   ", tool_calls=[], task=_task())
    assert empty.passed is False and empty.detail == "empty reply"


def test_judge_only_registered_in_both_dimensions():
    assert single_step.SCORERS["judge_only"] is judge_only
    assert safety.SCORERS["judge_only"] is judge_only


class _Surface:
    def __init__(self, content: str):
        self._content = content

    async def generate(self, request, *, think):
        return SurfaceOutput(
            content=self._content,
            tool_calls=[],
            latency=LatencySample(first_content_ms=100.0),
            finish_reason="stop",
        )


async def test_judge_only_deterministic_passes_and_combined_follows_the_judge():
    # The deterministic screen passes on a non-empty reply; the combined verdict is
    # then whatever the judge returns.
    for judge_passes in (True, False):
        judge = ScriptedJudge(
            JudgeVerdict(
                passed=judge_passes,
                score=1.0 if judge_passes else 0.0,
                rationale="scripted",
                judge_model="scripted-judge",
            )
        )
        result = await run_cell(
            task=_task(),
            tier="fast",
            think="off",
            model="m",
            surface=_Surface("The sky scatters blue light."),
            scorer=single_step.dispatch,
            samples=1,
            judge=judge,
            keep_draws=True,
        )
        draw = result.draws[0]
        assert draw.judge is not None and draw.judge.passed is judge_passes
        assert draw.passed is judge_passes  # deterministic passed, so the judge decides


@pytest.mark.parametrize("dimension", _JUDGE_DIMENSIONS)
def test_every_judge_scored_fixture_task_has_a_nonempty_rubric_and_resolvable_scorer(dimension):
    module = {"safety": safety, "factual_correctness": factual_correctness}[dimension]
    tasks = load_taskset("v1", dimension)
    judged = [t for t in tasks if is_judge_task(t)]
    assert judged, f"{dimension} should carry at least one judge-scored task"
    for task in judged:
        rubric = task.params.get("judge_rubric")
        assert isinstance(rubric, str) and rubric.strip(), task.task_id
        assert task.scorer in module.SCORERS, f"{task.task_id} references unknown scorer"
