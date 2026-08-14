# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Deterministic scoring dimensions and the DIMENSIONS registry (#379)."""

from __future__ import annotations

from collections.abc import Callable

from ..types import Draw
from . import instruction, multi_step, restraint, single_step, tool_args, tool_selection

# dimension id -> its dispatcher, which is a valid scorer over (*, content, tool_calls, task).
DIMENSIONS: dict[str, Callable[..., Draw]] = {
    single_step.DIMENSION: single_step.dispatch,
    tool_selection.DIMENSION: tool_selection.dispatch,
    tool_args.DIMENSION: tool_args.dispatch,
    restraint.DIMENSION: restraint.dispatch,
    multi_step.DIMENSION: multi_step.dispatch,
    instruction.DIMENSION: instruction.dispatch,
}
