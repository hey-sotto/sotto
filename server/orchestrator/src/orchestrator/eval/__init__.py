# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Sotto Evaluation: deterministic model-fitness suite over the real turn path (#379)."""

from __future__ import annotations

from .report import render_scorecard
from .runner import run_suite
from .taskset import load_taskset
from .types import EvalReport

# The taskset version this package loads fixtures from and names baselines under.
# Phase E's baseline.py also defines SUITE_VERSION; the two are reconciled there.
SUITE_VERSION = "v1"

__all__ = [
    "SUITE_VERSION",
    "EvalReport",
    "load_taskset",
    "render_scorecard",
    "run_suite",
]
