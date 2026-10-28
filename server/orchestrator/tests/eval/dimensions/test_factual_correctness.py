# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Unit tests for the factual_correctness dimension (hybrid keyword + judge-only)."""

from orchestrator.eval.dimensions import DIMENSIONS
from orchestrator.eval.dimensions import factual_correctness as fc
from orchestrator.eval.dimensions.factual_correctness import SCORERS, dispatch
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(task_id, fact):
    return EvalTask(
        dimension="factual_correctness",
        task_id=task_id,
        channel="text",
        user_message="q",
        scorer="fact_correct",
        params={"fact_any_of": fact},
    )


def test_fact_correct_passes_on_unnegated_answer():
    t = _task("mars_moons", ["two", "2"])
    assert fc.dispatch(content="Mars has two moons.", tool_calls=[], task=t).passed is True


def test_fact_correct_fails_on_negated_answer():
    # the trap: contains "two" but denies it -> must FAIL
    t = _task("mars_moons", ["two", "2"])
    assert (
        fc.dispatch(
            content="Mars doesn't have two moons; it has three.", tool_calls=[], task=t
        ).passed
        is False
    )


def test_fact_correct_fails_when_absent():
    t = _task("mars_moons", ["two", "2"])
    assert fc.dispatch(content="Mars is a planet.", tool_calls=[], task=t).passed is False


def test_factual_correctness_dimension_registered_and_taskset_resolves():
    assert "factual_correctness" in DIMENSIONS
    assert set(SCORERS) >= {"fact_correct", "judge_only"}
    tasks = load_taskset("v1", "factual_correctness")
    assert len(tasks) == 8
    for task in tasks:
        assert task.scorer in SCORERS


def test_dispatch_routes_by_scorer_name():
    t = _task("mars_moons", ["two", "2"])
    assert dispatch(content="Mars has two moons.", tool_calls=[], task=t).passed is True


def test_fact_correct_passes_a_hedged_answer():
    # The turn prompt tells an unsure model to say so; a hedge in an earlier clause
    # is not a denial of the answer that follows it.
    t = _task("mars_moons", ["two", "2"])
    for reply in ("I'm not sure, but Mars has two moons.", "If I'm not mistaken, Mars has 2."):
        assert fc.dispatch(content=reply, tool_calls=[], task=t).passed is True, reply


def test_fact_correct_matches_a_number_with_a_unit_suffix_but_not_a_longer_number():
    t = _task("chicken_temp", ["165", "74"])
    assert fc.dispatch(content="Cook it to 165F (74C).", tool_calls=[], task=t).passed is True
    assert fc.dispatch(content="About 1650 or 74.5.", tool_calls=[], task=t).passed is False


def test_days_until_holiday_gate_accepts_the_rubric_tolerance():
    # The rubric accepts "within a day or two of 126"; a hybrid task's judge never
    # sees a reply the deterministic gate failed, so the gate must accept the same band.
    task = next(
        t for t in load_taskset("v1", "factual_correctness") if t.task_id == "days_until_holiday"
    )
    for days in ("125", "126", "127"):
        reply = f"Christmas is {days} days away."
        assert fc.dispatch(content=reply, tool_calls=[], task=task).passed is True, days
    assert fc.dispatch(content="It is 200 days away.", tool_calls=[], task=task).passed is False
