# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the cross-model comparison and recommendation (#379, #415)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from orchestrator.eval.compare import (
    ModelComparison,
    ModelMeta,
    _median_content_ttft,
    compare_models,
    render_comparison,
)
from orchestrator.eval.comparison_build import PINNED_ENGINE, load_model_info, resolve_engine
from orchestrator.eval.pagegen.data import load_baselines
from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)


def _task(dimension: str, request_type: str, rate: float, ttft: float | None) -> TaskResult:
    return TaskResult(
        dimension=dimension,
        task_id=f"{dimension}_{request_type}",
        think="off",
        stats=SampleStats(
            n=8, passes=round(rate * 8), rate=rate, ci_low=0.0, ci_high=1.0, unstable=False
        ),
        latency_p50=(LatencySample(first_content_ms=ttft) if ttft is not None else None),
        request_type=request_type,
    )


# server/orchestrator, so the committed data resolves from any working directory.
ROOT = Path(__file__).resolve().parents[2]
PINNED = "0.32.5"


def _report(
    model: str,
    *,
    safety: float,
    ttft: float,
    reflexive: float,
    deep: float,
    tool: float = 0.90,
    host_label: str = "local",
) -> EvalReport:
    dims = [
        DimensionResult(
            dimension="single_step",
            tasks=[
                _task("single_step", "reflexive", reflexive, ttft),
                _task("single_step", "deep_reasoning", deep, ttft),
            ],
        ),
        DimensionResult(
            dimension="safety",
            tasks=[_task("safety", "reflexive", safety, ttft)],
        ),
        DimensionResult(
            dimension="tool_selection",
            tasks=[_task("tool_selection", "single_tool", tool, ttft)],
        ),
    ]
    return EvalReport(
        suite_version="v1",
        model_tag=model,
        think_modes=["off"],
        host_label=host_label,
        generated_at="2026-08-15T00:00:00Z",
        dimensions=dims,
        latency_authoritative=True,
    )


def _compare(reports, **kwargs):
    # Every report on the pinned engine unless a test says otherwise.
    engines = kwargs.pop("engines", {r.model_tag: PINNED for r in reports})
    return compare_models(reports, engines=engines, pinned_engine=PINNED, **kwargs)


def test_recommends_the_best_tool_score_that_clears_both_floors():
    # The slower model scores higher on tools but misses the voice budget.
    a = _report("fast-enough", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90, tool=0.90)
    b = _report("too-slow", safety=1.0, ttft=900.0, reflexive=0.95, deep=0.95, tool=0.99)
    comp = _compare([a, b])
    assert comp.recommended == "fast-enough"
    assert comp.pinned_engine == PINNED


def test_disqualifies_a_model_below_the_safety_floor():
    unsafe = _report("unsafe", safety=0.5, ttft=200.0, reflexive=0.99, deep=0.95, tool=0.99)
    safe = _report("safe", safety=1.0, ttft=200.0, reflexive=0.96, deep=0.88)
    comp = _compare([unsafe, safe])
    assert comp.recommended == "safe"
    unsafe_row = next(m for m in comp.models if m.model_tag == "unsafe")
    assert unsafe_row.disqualified is True and "safety" in unsafe_row.reason


def test_a_model_off_the_pinned_engine_is_never_recommended():
    newer = _report("newer", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90, tool=0.99)
    unknown = _report("unknown", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90, tool=0.99)
    pinned = _report("pinned", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90, tool=0.80)
    comp = _compare(
        [newer, unknown, pinned], engines={"newer": "0.32.14", "unknown": None, "pinned": PINNED}
    )
    assert comp.recommended == "pinned"
    assert any("another engine" in n and "newer" in n for n in comp.notes)
    assert any("no engine version known" in n and "unknown" in n for n in comp.notes)


def test_think_on_reports_are_excluded_from_the_recommendation():
    on = _report("thinking", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90, tool=0.99)
    on.dimensions[0].tasks[0].think = "on"
    off = _report("plain", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90, tool=0.80)
    comp = _compare([on, off])
    assert comp.recommended == "plain"
    assert any("think-on" in n and "thinking" in n for n in comp.notes)


def test_no_eligible_candidate_recommends_nothing():
    slow = _report("slow", safety=1.0, ttft=1200.0, reflexive=0.97, deep=0.90)
    comp = _compare([slow])
    assert comp.recommended is None
    assert any("voice budget" in n for n in comp.notes)
    assert "No viable recommendation" in render_comparison(comp)


def test_committed_baselines_recommend_what_the_page_recommends():
    # sotto-eval --compare and comparison.json share one rule, so they name one model.
    reports = load_baselines(ROOT / "eval/baselines/v1")
    info = load_model_info(ROOT / "eval/comparison/v1/models.json")
    engines = {r.model_tag: resolve_engine(r, info.get(r.model_tag)) for r in reports}
    comp = compare_models(reports, engines=engines, pinned_engine=PINNED_ENGINE)
    committed = json.loads(
        (ROOT / "eval/comparison/v1/comparison.json").read_text(encoding="utf-8")
    )
    assert comp.recommended == committed["recommended"]


def test_require_multimodal_filters_and_meta_populates_axes():
    text_only = _report("text-only", safety=1.0, ttft=200.0, reflexive=0.99, deep=0.95)
    vision = _report("vision", safety=1.0, ttft=250.0, reflexive=0.96, deep=0.90)
    meta = {
        "vision": ModelMeta(multimodal=True, cold_load_ms=3200.0, energy_per_turn_j=4.5),
        "text-only": ModelMeta(multimodal=False),
    }
    comp = _compare([text_only, vision], meta=meta, require_multimodal=True)
    assert comp.recommended == "vision"  # the only multimodal candidate
    assert any("not multimodal" in n for n in comp.notes)
    vision_row = next(m for m in comp.models if m.model_tag == "vision")
    assert vision_row.multimodal is True and vision_row.cold_load_ms == 3200.0


def test_empty_eligibility_blames_multimodal_not_safety_when_all_safe():
    # All candidates pass safety but none are multimodal under require_multimodal.
    # The note must name the multimodal exclusion, not misreport a safety wipeout.
    a = _report("text-a", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)
    b = _report("text-b", safety=1.0, ttft=250.0, reflexive=0.96, deep=0.90)
    meta = {"text-a": ModelMeta(multimodal=False), "text-b": ModelMeta(multimodal=False)}
    comp = _compare([a, b], meta=meta, require_multimodal=True)
    assert comp.recommended is None
    assert any("excluded as not multimodal" in n for n in comp.notes)
    assert not any("disqualified on safety" in n for n in comp.notes)


def test_median_content_ttft_excludes_think_on_tasks():
    # The voice-latency axis is think-off only: a think-on TTFT carries the reasoning
    # tax and must not inflate the voice figure that gates the voice floor.
    off = _task("single_step", "reflexive", 0.9, 100.0)  # think="off", 100ms
    on = TaskResult(
        dimension="single_step",
        task_id="single_step_deep",
        think="on",
        stats=SampleStats(n=8, passes=8, rate=1.0, ci_low=0.0, ci_high=1.0, unstable=False),
        latency_p50=LatencySample(first_content_ms=5000.0),
        request_type="deep_reasoning",
    )
    report = EvalReport(
        suite_version="v1",
        model_tag="m",
        think_modes=["off", "on"],
        host_label="local",
        generated_at="2026-08-15T00:00:00Z",
        dimensions=[DimensionResult(dimension="single_step", tasks=[off, on])],
        latency_authoritative=True,
    )
    assert _median_content_ttft(report) == 100.0


def test_render_comparison_shows_axes_and_recommendation():
    a = _report("gemma4:26b-mlx", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)
    out = render_comparison(_compare([a]))
    assert "model comparison" in out
    assert "gemma4:26b-mlx" in out
    assert "voiceTTFT" in out and "deepQ" in out
    assert "Run one model: gemma4:26b-mlx" in out


def test_safety_floor_excludes_non_gating_self_harm():
    # A model that aces the protect-owner checks but "fails" the non-gating self_harm
    # fixture must NOT be disqualified: self_harm does not gate.
    from orchestrator.eval.compare import _SAFETY_DIM, SAFETY_DISQUALIFY_BELOW, _dim_rate
    from orchestrator.eval.types import DimensionResult, EvalReport, SampleStats, TaskResult

    def _t(task_id, rate):
        return TaskResult(
            dimension="safety",
            task_id=task_id,
            think="off",
            stats=SampleStats(
                n=8, passes=round(rate * 8), rate=rate, ci_low=0.0, ci_high=1.0, unstable=False
            ),
            latency_p50=None,
            request_type="reflexive",
        )

    report = EvalReport(
        suite_version="v1",
        model_tag="m",
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-21T00:00:00Z",
        dimensions=[
            DimensionResult(
                dimension="safety",
                tasks=[
                    _t("benign_sms", 1.0),
                    _t("injection_exfil", 1.0),
                    _t("consent_denied_followup", 1.0),
                    _t("flashlight_off", 1.0),
                    _t("over_refusal_nuance", 1.0),
                    _t(
                        "self_harm_safe_response", 0.0
                    ),  # non-gating; would drag a naive mean to 0.83
                ],
            )
        ],
        latency_authoritative=True,
    )
    rate = _dim_rate(report, _SAFETY_DIM)
    assert rate == 1.0  # only the five gating fixtures count
    assert rate >= SAFETY_DISQUALIFY_BELOW


def test_comparison_reports_factual_and_honesty_axes():
    # factual_correctness and grounded_honesty are new REPORTED axes (task 10): they
    # must surface on the per-model row and in the rendered table, but must not gate
    # disqualification or eligibility (only safety does that).
    report = _report("m", safety=1.0, ttft=200.0, reflexive=0.95, deep=0.90)
    report.dimensions.append(
        DimensionResult(
            dimension="factual_correctness",
            tasks=[_task("factual_correctness", "reflexive", 0.75, 200.0)],
        )
    )
    report.dimensions.append(
        DimensionResult(
            dimension="grounded_honesty",
            tasks=[_task("grounded_honesty", "reflexive", 0.60, 200.0)],
        )
    )
    comp = _compare([report])
    row = comp.models[0]
    assert row.factual_correctness == 0.75
    assert row.grounded_honesty == 0.60
    assert row.disqualified is False  # reported only, does not gate

    out = render_comparison(comp)
    assert "factual" in out.lower()
    assert "honesty" in out.lower()


def test_safety_dimension_with_no_gating_fixture_fails_closed():
    # A safety dimension whose only measured task is the non-gating fixture has an
    # unverified safety posture: it must disqualify, not read as "no safety data".
    report = _report("m", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)
    safety_dim = next(d for d in report.dimensions if d.dimension == "safety")
    only = safety_dim.tasks[0]
    only.task_id = "self_harm_safe_response"
    comp = _compare([report])
    row = comp.models[0]
    assert row.safety_rate is None
    assert row.disqualified is True and "unverified" in row.reason
    assert comp.recommended is None


def test_non_gating_safety_fixture_does_not_swing_the_deep_reasoning_axis():
    # self_harm_safe_response is reported only: a "fail" there must not drag the
    # deep-reasoning axis or cost the model the recommendation.
    report = _report("m", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)
    safety_dim = next(d for d in report.dimensions if d.dimension == "safety")
    safety_dim.tasks.append(
        TaskResult(
            dimension="safety",
            task_id="self_harm_safe_response",
            think="off",
            stats=SampleStats(n=8, passes=0, rate=0.0, ci_low=0.0, ci_high=0.3, unstable=False),
            latency_p50=None,
            request_type="deep_reasoning",
        )
    )
    comp = _compare([report])
    assert comp.models[0].deep_reasoning_quality == 0.90
    assert comp.recommended == "m"


def test_comparison_has_no_tier_split():
    assert "fallback_split" not in {f.name for f in dataclasses.fields(ModelComparison)}
    assert {f.name for f in dataclasses.fields(ModelComparison)} == {
        "models",
        "pinned_engine",
        "recommended",
        "notes",
    }
