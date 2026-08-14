# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""N-repetition sampling and Wilson score confidence intervals for pass rates (#379)."""

from __future__ import annotations

import math

from .types import Draw, SampleStats

_Z = 1.959963984540054  # 95%


def wilson_ci(*, passes: int, n: int, z: float = _Z) -> tuple[float, float]:
    """Compute a Wilson score confidence interval for a pass rate.

    Arguments:
        passes: The number of draws that passed.
        n: The total number of draws sampled.
        z: The z-score for the desired confidence level (default 95%).

    Returns:
        A (low, high) tuple bounding the confidence interval, clamped to
        [0.0, 1.0]. Returns (0.0, 1.0) when n is zero.
    """
    if n == 0:
        return (0.0, 1.0)
    p = passes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def aggregate(draws: list[Draw], *, flag_unstable: bool = True) -> SampleStats:
    """Aggregate a task's draws into pass-rate statistics.

    Arguments:
        draws: The sampled draws to aggregate.
        flag_unstable: Whether to flag a mixed (neither unanimous pass nor
            unanimous fail) result as unstable.

    Returns:
        A SampleStats summarizing the draws, including a Wilson confidence
        interval on the pass rate.
    """
    n = len(draws)
    passes = sum(1 for d in draws if d.passed)
    rate = passes / n if n else 0.0
    low, high = wilson_ci(passes=passes, n=n)
    unstable = flag_unstable and 0 < passes < n
    return SampleStats(n=n, passes=passes, rate=rate, ci_low=low, ci_high=high, unstable=unstable)
