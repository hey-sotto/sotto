# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.report import render_scorecard
from orchestrator.eval.types import DimensionResult, EvalReport, SampleStats, TaskResult, Verdict


def _report():
    tr = TaskResult(
        dimension="single_step",
        task_id="cap",
        tier="fast",
        think="off",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.6, ci_high=1.0, unstable=False),
        latency_p50=None,
    )
    return EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="single_step", tasks=[tr])],
        verdicts=[Verdict(name="fast_fit", fired=True, passed=True, rationale="FAST FIT")],
        latency_authoritative=True,
    )


def test_render_scorecard_includes_model_tag_dimension_and_verdict():
    out = render_scorecard(_report())
    assert "gemma4:26b-mlx" in out
    assert "single_step" in out
    assert "FAST FIT" in out
    assert "100" in out  # the 100% pass rate


def test_render_scorecard_flags_reference_latency_when_not_authoritative():
    r = _report()
    r.latency_authoritative = False
    r.host_label = "reference:mac-mini"
    out = render_scorecard(r)
    assert "reference" in out.lower()
