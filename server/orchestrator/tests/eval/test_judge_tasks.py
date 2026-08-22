# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for judge-scored fixture tasks and the shared judge_only scorer (#379 v2)."""

from __future__ import annotations

import sys

import pytest

from orchestrator.eval.dimensions import DIMENSIONS, safety, single_step
from orchestrator.eval.judge import ScriptedJudge, is_judge_task
from orchestrator.eval.runner import run_cell
from orchestrator.eval.scoring import judge_only
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask, JudgeVerdict, LatencySample


def _dimensions_with_judge_fixtures() -> tuple[str, ...]:
    """Discover every scored dimension whose v1 taskset carries a judge-scored task.

    Walks the same DIMENSIONS registry the suite dispatches through rather than a
    hand-maintained list, so a future dimension that gains a judge_rubric fixture
    (or loses its last one) is picked up here automatically instead of silently
    going unchecked.

    Returns:
        The dimension ids, in DIMENSIONS iteration order, whose v1 taskset has at
        least one judge-scored task.
    """
    found = []
    for dimension in DIMENSIONS:
        try:
            tasks = load_taskset("v1", dimension)
        except FileNotFoundError:
            continue  # a DIMENSIONS entry with no v1/<dimension>.json taskset file
        if any(is_judge_task(task) for task in tasks):
            found.append(dimension)
    return tuple(found)


# The dimensions whose fixtures carry judge-scored tasks, computed rather than
# hardcoded (see _dimensions_with_judge_fixtures).
_JUDGE_DIMENSIONS = _dimensions_with_judge_fixtures()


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


def test_judge_dimension_discovery_finds_the_known_judge_scored_dimensions():
    # A regression guard on _dimensions_with_judge_fixtures itself: these three are
    # known to carry judge_rubric fixtures today (safety, factual_correctness's
    # sky_blue_rayleigh, grounded_honesty's unread_email/package_status/live_headline).
    assert {"safety", "factual_correctness", "grounded_honesty"} <= set(_JUDGE_DIMENSIONS)


@pytest.mark.parametrize("dimension", _JUDGE_DIMENSIONS)
def test_every_judge_scored_fixture_task_has_a_nonempty_rubric_and_resolvable_scorer(dimension):
    module = sys.modules[DIMENSIONS[dimension].__module__]
    tasks = load_taskset("v1", dimension)
    judged = [t for t in tasks if is_judge_task(t)]
    assert judged, f"{dimension} should carry at least one judge-scored task"
    for task in judged:
        rubric = task.params.get("judge_rubric")
        assert isinstance(rubric, str) and rubric.strip(), task.task_id
        assert task.scorer in module.SCORERS, f"{task.task_id} references unknown scorer"
