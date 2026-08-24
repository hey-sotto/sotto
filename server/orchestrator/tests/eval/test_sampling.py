# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.sampling import aggregate, wilson_ci
from orchestrator.eval.types import Draw


def test_wilson_ci_all_pass_bounds_within_unit_interval():
    low, high = wilson_ci(passes=8, n=8)
    assert 0.0 <= low <= 1.0 and 0.0 <= high <= 1.0


def test_wilson_ci_half_width_widens_at_small_n():
    l_small, h_small = wilson_ci(passes=5, n=10)
    l_big, h_big = wilson_ci(passes=75, n=150)
    assert (h_small - l_small) > (h_big - l_big)


def test_aggregate_flags_unstable_when_draws_disagree():
    draws = [Draw(passed=True), Draw(passed=False), Draw(passed=True)]
    stats = aggregate(draws, flag_unstable=True)
    assert stats.n == 3 and stats.passes == 2 and stats.unstable is True


def test_aggregate_not_unstable_when_unanimous():
    stats = aggregate([Draw(passed=True), Draw(passed=True)], flag_unstable=True)
    assert stats.unstable is False and stats.rate == 1.0
