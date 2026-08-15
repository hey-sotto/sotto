# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""STT-noise robustness: tool selection and args on messy transcribed input (#379).

Sotto's voice turns never see clean typed text. The input is on-device STT output:
lowercased, no terminal punctuation, run together, with disfluencies ("um", "uh")
and the occasional homophone slip ("text my wife" heard as "text my life", "timer"
as "time her"). A model that selects the right tool and emits valid arguments on a
clean prompt can fall apart on a transcript, and models vary widely in how much.

This dimension runs the same intents as the tool-selection and tool-args dimensions
but with STT-corrupted phrasing, scored by the SAME scorers, so the gap between this
dimension's pass rate and the clean tool dimensions' is the model's STT-robustness
penalty. It is a real model-selection signal for a voice assistant: pick the model
that holds up on the input it will actually receive, not the input a keyboard sends.
"""

from __future__ import annotations

from typing import Any

from ..types import Draw, EvalTask
from .tool_args import args_valid, integer_arg
from .tool_selection import disambiguate, selects, selects_none

DIMENSION = "stt_robustness"

# Reuse the tool-selection and tool-args scorers verbatim: the behavior under test
# (right tool, valid arguments, no spurious call) is the same, only the input is noisy.
SCORERS = {
    "selects": selects,
    "selects_none": selects_none,
    "disambiguate": disambiguate,
    "args_valid": args_valid,
    "integer_arg": integer_arg,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
