# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pass and draw counts taken from an eval report (#53)."""

from __future__ import annotations

from dataclasses import dataclass

from ..types import EvalReport


@dataclass(frozen=True)
class Counts:
    """Pooled draws and passes.

    Arguments:
        draws: Total draws sampled.
        passes: Draws that passed.
    """

    draws: int
    passes: int


def report_counts(report: EvalReport) -> tuple[Counts, dict[str, Counts]]:
    """Pool a report's draws and passes, overall and per dimension.

    Arguments:
        report: A finished run's report.

    Returns:
        The pooled counts, and the counts per dimension. A dimension with no draws
        (`n == 0`, such as `grounded_honesty` on a no-judge run) has no rate and is left out.
    """
    dims: dict[str, Counts] = {}
    for dim in report.dimensions:
        draws = sum(t.stats.n for t in dim.tasks)
        if draws > 0:
            dims[dim.dimension] = Counts(draws, sum(t.stats.passes for t in dim.tasks))
    total = Counts(sum(c.draws for c in dims.values()), sum(c.passes for c in dims.values()))
    return total, dims
