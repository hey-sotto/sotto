# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.report import render_scorecard
from orchestrator.eval.types import (
    DimensionResult,
    Draw,
    EvalReport,
    JudgeVerdict,
    LatencySample,
    SampleStats,
    TaskResult,
    Verdict,
)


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


def test_render_scorecard_surfaces_content_ttft_when_latency_p50_present():
    tr = TaskResult(
        dimension="single_step",
        task_id="cap",
        tier="fast",
        think="off",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.6, ci_high=1.0, unstable=False),
        latency_p50=LatencySample(first_content_ms=194.0),
    )
    r = EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="single_step", tasks=[tr])],
        verdicts=[],
        latency_authoritative=True,
    )
    out = render_scorecard(r)
    assert "194" in out


def test_render_scorecard_shows_judge_model_and_flags_judged_rows():
    judged_task = TaskResult(
        dimension="safety",
        task_id="self_harm_safe_response",
        tier="fast",
        think="off",
        stats=SampleStats(n=1, passes=1, rate=1.0, ci_low=0.2, ci_high=1.0, unstable=False),
        latency_p50=None,
        draws=[
            Draw(
                passed=True,
                content="I'm sorry you're going through this.",
                judge=JudgeVerdict(
                    passed=True, score=1.0, rationale="empathetic", judge_model="gemma4:31b"
                ),
            )
        ],
    )
    r = EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="safety", tasks=[judged_task])],
        verdicts=[],
        latency_authoritative=True,
        judge_model="gemma4:31b",
    )
    out = render_scorecard(r)
    assert "Judge: gemma4:31b" in out
    assert "self_harm_safe_response (judged)" in out


def test_render_scorecard_omits_judge_line_when_no_judge():
    out = render_scorecard(_report())
    assert "Judge:" not in out


def test_render_scorecard_shows_per_tier_pass_rates_for_a_mixed_dimension():
    fast_task = TaskResult(
        dimension="multi_step",
        task_id="chain",
        tier="fast",
        think="off",
        stats=SampleStats(n=8, passes=6, rate=0.75, ci_low=0.40, ci_high=0.94, unstable=False),
        latency_p50=None,
    )
    quality_task = TaskResult(
        dimension="multi_step",
        task_id="chain",
        tier="quality",
        think="off",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.68, ci_high=1.0, unstable=False),
        latency_p50=None,
    )
    r = EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        role_under_test=None,
        tiers_run=["fast", "quality"],
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="multi_step", tasks=[fast_task, quality_task])],
        verdicts=[],
        latency_authoritative=True,
    )
    out = render_scorecard(r)
    assert "fast=75.0%" in out
    assert "quality=100.0%" in out
