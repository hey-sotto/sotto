# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Recommendation rules: collapse-to-fast, escalate-to-quality, fitness verdicts (#379 §6-§8)."""

from __future__ import annotations

from .types import DimensionResult


def dimension_rate(dim: DimensionResult) -> float:
    if not dim.tasks:
        return 0.0
    return sum(t.stats.rate for t in dim.tasks) / len(dim.tasks)


def delta_outside_ci(
    *, q_rate: float, q_ci: tuple[float, float], f_rate: float, f_ci: tuple[float, float]
) -> bool:
    """A delta is real only when the two Wilson bands do not overlap."""
    return q_ci[0] > f_ci[1] or f_ci[0] > q_ci[1]
