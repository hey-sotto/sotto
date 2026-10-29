# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval import rules
from orchestrator.eval.rules import dimension_rate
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


def test_rules_keeps_only_dimension_rate():
    for gone in (
        "collapse_to_fast",
        "escalate_to_quality",
        "fast_fit",
        "quality_fit",
        "only_fit",
        "veto_gates",
        "delta_outside_ci",
        "dimension_tier_rates",
    ):
        assert not hasattr(rules, gone)


def test_dimension_rate_is_none_for_a_dimension_that_ran_no_task():
    assert dimension_rate(DimensionResult(dimension="grounded_honesty", tasks=[])) is None
