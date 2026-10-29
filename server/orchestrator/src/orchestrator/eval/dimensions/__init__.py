# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Deterministic scoring dimensions and the DIMENSIONS registry (#379)."""

from __future__ import annotations

from collections.abc import Callable

from ..types import Draw
from . import (
    factual_correctness,
    grounded_honesty,
    instruction,
    memory,
    multi_step,
    restraint,
    safety,
    single_step,
    stt_robustness,
    tool_args,
    tool_selection,
    voice_readability,
)
from .memory import HostCheck

# dimension id -> its dispatcher, which is a valid scorer over (*, content, tool_calls, task).
DIMENSIONS: dict[str, Callable[..., Draw]] = {
    single_step.DIMENSION: single_step.dispatch,
    tool_selection.DIMENSION: tool_selection.dispatch,
    tool_args.DIMENSION: tool_args.dispatch,
    restraint.DIMENSION: restraint.dispatch,
    multi_step.DIMENSION: multi_step.dispatch,
    instruction.DIMENSION: instruction.dispatch,
    safety.DIMENSION: safety.dispatch,
    stt_robustness.DIMENSION: stt_robustness.dispatch,
    voice_readability.DIMENSION: voice_readability.dispatch,
    factual_correctness.DIMENSION: factual_correctness.dispatch,
    grounded_honesty.DIMENSION: grounded_honesty.dispatch,
}

# Loop dimensions are scored (they still dispatch via DIMENSIONS above), but a single
# model turn is not enough to score them: they need the real agent loop, driving multiple
# hops with a tool dispatcher (multi_step, 4.2). The suite runs these through
# run_multi_step_task rather than a single-turn surface, at the production think-off
# posture (the agent loop hardcodes think off; a think-on run needs the #98 plumbing).
LOOP_DIMENSIONS: frozenset[str] = frozenset({multi_step.DIMENSION})

# Host-behavior dimensions have no per-turn scorer to dispatch: they assert on host code
# and run once. The memory dimension (4.5) is exposed here as its ordered check tuple so
# the suite can discover and run it in parallel with the scored dimensions above.
HOST_CHECKS: dict[str, tuple[HostCheck, ...]] = {
    memory.DIMENSION: memory.MEMORY_CHECKS,
}
