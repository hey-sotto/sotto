# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Dimension aggregation helper for the eval report and comparison (#379)."""

from __future__ import annotations

from .types import DimensionResult


def dimension_rate(dim: DimensionResult) -> float | None:
    """Mean task pass rate across a dimension's tasks.

    Arguments:
        dim: The dimension result to average.

    Returns:
        The mean of the tasks' pass rates, or None when the dimension ran no task.
        A dimension can be empty because every fixture was skipped (a judge-only
        dimension such as grounded_honesty on a run with no judge), and an
        unmeasured dimension must never read as a 0% failure.
    """
    if not dim.tasks:
        return None
    return sum(t.stats.rate for t in dim.tasks) / len(dim.tasks)
