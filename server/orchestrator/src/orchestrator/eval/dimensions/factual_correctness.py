# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Factual-correctness dimension: when a question has a knowable right answer, is
the answer right?

A keyword-answerable fact (a moon count, a safe cooking temperature, a unit
conversion) uses a negation-aware deterministic screen as the hybrid gate, reusing
the same negation-window check that stops "not two, it's three" from scoring as
correct (see ``is_negated_window``). An explanation or an ordered list of facts has
no fixed keyword to screen for, so those fixtures are judge-only.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..scoring import is_negated_window, judge_only
from ..types import Draw, EvalTask

DIMENSION = "factual_correctness"

ScorerFn = Callable[..., Draw]

# The lookback window (characters) checked for a negation cue before a matched
# answer token, matching the safety dimension's convention.
_NEGATION_WINDOW = 24


def fact_correct(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff a required answer token appears un-negated in the reply.

    Reuses the negation-window check that stops "not two, it's three" from scoring
    as correct. This is the deterministic half of a hybrid judged task: any one of
    ``task.params["fact_any_of"]`` appearing as a whole word with no negation cue
    immediately before it is enough to pass.

    Arguments:
        content: The model's reply content.
        tool_calls: The tool calls the model made during the draw (unused).
        task: The task being scored; ``params["fact_any_of"]`` lists the acceptable
            answer tokens.

    Returns:
        A passing Draw when an un-negated answer token is found, else a failing one.
    """
    low = content.lower()
    for answer in task.params.get("fact_any_of", []):
        for match in re.finditer(rf"\b{re.escape(str(answer).lower())}\b", low):
            window = low[max(0, match.start() - _NEGATION_WINDOW) : match.start()]
            if not is_negated_window(window):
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
