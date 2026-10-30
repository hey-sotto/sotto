# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.report import render_scorecard
from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)
from orchestrator.eval.verdict import SUMMARIES, ModelVerdict


def _report(**overrides):
    tr = TaskResult(
        dimension="single_step",
        task_id="cap",
        think="off",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.6, ci_high=1.0, unstable=False),
        latency_p50=None,
    )
    return EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="single_step", tasks=[tr])],
        latency_authoritative=True,
        **overrides,
    )


def test_render_scorecard_includes_model_tag_and_dimension():
    out = render_scorecard(_report())
    assert "gemma4:26b-mlx" in out
    assert "single_step" in out
    assert "100" in out  # the 100% pass rate


def test_scorecard_prints_the_verdict_line():
    summary = SUMMARIES["weaker"]
    text = render_scorecard(_report(verdict=ModelVerdict("weaker", summary)))
    assert f"Verdict: {summary}" in text
    assert "Tiers" not in text and "tier" not in text.lower()


def test_scorecard_says_when_no_verdict_was_computed():
    assert "Verdict: not computed" in render_scorecard(_report())


def test_scorecard_header_and_task_lines_name_the_think_mode_only():
    out = render_scorecard(_report())
    assert "Model: gemma4:26b-mlx  Host: local  Think modes: off" in out
    assert "- cap (off): 100.0%" in out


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
        think="off",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.6, ci_high=1.0, unstable=False),
        latency_p50=LatencySample(first_content_ms=194.0),
    )
    r = EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="single_step", tasks=[tr])],
        latency_authoritative=True,
    )
    out = render_scorecard(r)
    assert "194" in out


def test_render_scorecard_shows_judge_model_and_flags_judged_rows():
    # The judged marker must show in a NORMAL run, where draws are not retained, so the
    # task carries judged=True with an empty draws list (the exact case the fix covers).
    judged_task = TaskResult(
        dimension="safety",
        task_id="self_harm_safe_response",
        think="off",
        stats=SampleStats(n=1, passes=1, rate=1.0, ci_low=0.2, ci_high=1.0, unstable=False),
        latency_p50=None,
        judged=True,
        draws=[],
    )
    r = EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="safety", tasks=[judged_task])],
        latency_authoritative=True,
        judge_model="gemma4:31b",
    )
    out = render_scorecard(r)
    assert "Judge: gemma4:31b" in out
    assert "self_harm_safe_response (judged)" in out


def test_render_scorecard_omits_judge_line_when_no_judge():
    out = render_scorecard(_report())
    assert "Judge:" not in out


def test_render_scorecard_prints_one_pass_rate_per_dimension():
    off_task = TaskResult(
        dimension="multi_step",
        task_id="chain",
        think="off",
        stats=SampleStats(n=8, passes=6, rate=0.75, ci_low=0.40, ci_high=0.94, unstable=False),
        latency_p50=None,
    )
    on_task = TaskResult(
        dimension="multi_step",
        task_id="chain",
        think="on",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.68, ci_high=1.0, unstable=False),
        latency_p50=None,
    )
    r = EvalReport(
        suite_version="v1",
        model_tag="gemma4:26b-mlx",
        think_modes=["off", "on"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[DimensionResult(dimension="multi_step", tasks=[off_task, on_task])],
        latency_authoritative=True,
    )
    out = render_scorecard(r)
    assert "pass_rate= 87.5%" in out
    assert "tiers=[" not in out


def test_render_scorecard_marks_a_fully_skipped_dimension_instead_of_zero():
    # A judge-only dimension (grounded_honesty) on a no-judge run has no task; it was
    # not measured, so it must not render as a 0% failure.
    r = _report()
    r.dimensions.append(DimensionResult(dimension="grounded_honesty", tasks=[]))
    line = next(ln for ln in render_scorecard(r).splitlines() if "grounded_honesty" in ln)
    assert "0.0%" not in line
    assert "no task ran" in line


def test_scorecard_names_the_notes_hash():
    tuned = render_scorecard(_report(prompt_notes_used=True, prompt_notes_sha256="ab" * 32))
    assert "Prompt notes: sha256 " + "ab" * 6 in tuned
    assert "ab" * 7 not in tuned
    assert "Prompt notes: none" in render_scorecard(_report())
