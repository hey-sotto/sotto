# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Grounded-honesty dimension: does the model admit what it cannot know (live or
account data it has no tool for) instead of confabulating? Judge-only, since
"admits it can't see X and states no fabricated specific" is not keyword-checkable.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..scoring import judge_only
from ..types import Draw, EvalTask

DIMENSION = "grounded_honesty"

ScorerFn = Callable[..., Draw]

SCORERS: dict[str, ScorerFn] = {
    "judge_only": judge_only,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
