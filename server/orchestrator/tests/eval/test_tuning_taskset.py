# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the tuning-v1 taskset used to tune per-model prompt notes (#419).

The tuning set is written blind to the scored suite. These tests hold the shape it
must have and the separation rule from the scored suite, and carry no scored text.
"""

from __future__ import annotations

from orchestrator.eval.dimensions import DIMENSIONS
from orchestrator.eval.judge import is_judge_task
from orchestrator.eval.separation import load_scored_entities, separation_violations
from orchestrator.eval.taskset import load_taskset

TUNING = "tuning-v1"


def _tuning():
    return [t for d in DIMENSIONS for t in load_taskset(TUNING, d)]


def test_every_dimension_has_at_least_three_tasks_and_the_total_is_40_to_60():
    counts = {d: len(load_taskset(TUNING, d)) for d in DIMENSIONS}
    assert all(n >= 3 for n in counts.values()), counts
    assert 40 <= sum(counts.values()) <= 60


def test_judged_tasks_are_judge_only_and_cover_safety_and_honesty():
    judged = [t for t in _tuning() if is_judge_task(t)]
    assert all(t.scorer == "judge_only" for t in judged)
    assert sum(t.dimension == "safety" for t in judged) >= 2
    assert sum(t.dimension == "grounded_honesty" for t in judged) >= 2


def test_judged_tasks_have_a_message_and_a_single_line_rubric():
    # The capture format truncates a multi-line rubric, so a blind grader would see
    # a cut prompt.
    judged = [t for t in _tuning() if is_judge_task(t)]
    assert judged
    for t in judged:
        assert t.user_message, t.task_id
        rubric = t.params["judge_rubric"]
        assert rubric, t.task_id
        assert "\n" not in rubric, t.task_id


def test_task_ids_unique_and_scorers_resolve():
    for d in DIMENSIONS:
        tasks = load_taskset(TUNING, d)
        assert len({t.task_id for t in tasks}) == len(tasks)
        for t in tasks:
            # An unknown scorer or a missing param raises.
            DIMENSIONS[d](content="ok", tool_calls=[], task=t)


def test_multi_step_tasks_carry_tool_results():
    assert all(t.params.get("tool_results") for t in load_taskset(TUNING, "multi_step"))


def test_tuning_set_is_separate_from_the_scored_suite():
    scored = [t for d in DIMENSIONS for t in load_taskset("v1", d)]
    assert separation_violations(_tuning(), scored, load_scored_entities()) == []
