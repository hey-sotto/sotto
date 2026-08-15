# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Sotto Evaluation: deterministic model-fitness suite over the real turn path (#379)."""

from __future__ import annotations

from .baseline import SUITE_VERSION
from .compare import ModelComparison, compare_models, render_comparison
from .report import render_scorecard, render_sweep, render_think_sweep
from .runner import run_suite, run_sweep, run_think_sweep
from .taskset import load_taskset
from .types import EvalReport

# The taskset version this package loads fixtures from and names baselines
# under. baseline.py is the canonical definition; re-exported here so the
# rest of the package (and its consumers) has one place to import it from.

__all__ = [
    "SUITE_VERSION",
    "EvalReport",
    "ModelComparison",
    "compare_models",
    "load_taskset",
    "render_comparison",
    "render_scorecard",
    "render_sweep",
    "render_think_sweep",
    "run_suite",
    "run_sweep",
    "run_think_sweep",
]
