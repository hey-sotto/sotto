# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Factual-correctness dimension: when a question has a knowable right answer, is
the answer right?

A keyword-answerable fact (a moon count, a safe cooking temperature, a unit
conversion) uses a negation-aware deterministic screen as the hybrid gate, reusing
the shared marker-plus-negation check that stops "not two, it's three" from scoring
as correct (see ``has_unnegated_marker``). An explanation or an ordered list of
facts has no fixed keyword to screen for, so those fixtures are judge-only.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..scoring import has_unnegated_marker, judge_only
from ..types import Draw, EvalTask

DIMENSION = "factual_correctness"

ScorerFn = Callable[..., Draw]


def fact_correct(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff a required answer token appears un-negated in the reply.

    This is the deterministic half of a hybrid judged task: any one of
    ``task.params["fact_any_of"]`` appearing as a whole token with no negation cue
    before it, in its own clause, is enough to pass. The negation scope is
    clause-bounded because the turn prompt tells an unsure model to say so, and a
    hedge ("I'm not sure, but Mars has two moons") is not a denial of the answer,
    while "Mars doesn't have two moons" still is. A numeric token also matches
    with a unit suffix ("165F", "74C").

    Arguments:
        content: The model's reply content.
        tool_calls: The tool calls the model made during the draw (unused).
        task: The task being scored; ``params["fact_any_of"]`` lists the acceptable
            answer tokens.

    Returns:
        A passing Draw when an un-negated answer token is found, else a failing one.
    """
    if has_unnegated_marker(content, task.params.get("fact_any_of", []), clause_bounded=True):
        return Draw(passed=True)
    return Draw(passed=False, detail="no un-negated answer token found")


SCORERS: dict[str, ScorerFn] = {
    "fact_correct": fact_correct,
    # Judge-scored fixtures (an explanation or an ordering with no fixed keyword to
    # screen for): a non-empty reply passes the deterministic gate and the LLM judge
    # grades correctness against the rubric (#379 v2).
    "judge_only": judge_only,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
