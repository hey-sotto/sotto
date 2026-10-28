# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.rules import delta_outside_ci, dimension_rate
from orchestrator.eval.types import DimensionResult, SampleStats, TaskResult


def _tr(rate, low, high, n=8):
    return TaskResult(
        dimension="d",
        task_id="t",
        tier="fast",
        think="off",
        stats=SampleStats(
            n=n, passes=round(rate * n), rate=rate, ci_low=low, ci_high=high, unstable=False
        ),
        latency_p50=None,
    )


def test_dimension_rate_is_mean_of_task_rates():
    dim = DimensionResult(dimension="d", tasks=[_tr(1.0, 0.6, 1.0), _tr(0.5, 0.2, 0.8)])
    assert dimension_rate(dim) == 0.75


def test_delta_outside_ci_true_when_bands_disjoint():
    # quality 0.94 [0.90,0.97] vs fast 0.80 [0.72,0.86] => 14pp, bands disjoint
    assert delta_outside_ci(q_rate=0.94, q_ci=(0.90, 0.97), f_rate=0.80, f_ci=(0.72, 0.86)) is True


def test_delta_inside_ci_false_when_bands_overlap():
    assert delta_outside_ci(q_rate=0.92, q_ci=(0.85, 0.96), f_rate=0.90, f_ci=(0.83, 0.95)) is False


def test_dimension_rate_is_none_for_a_dimension_that_ran_no_task():
    assert dimension_rate(DimensionResult(dimension="grounded_honesty", tasks=[])) is None
