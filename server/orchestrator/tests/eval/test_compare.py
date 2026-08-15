# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the cross-model comparison and recommendation (#379)."""

from __future__ import annotations

from orchestrator.eval.compare import ModelMeta, compare_models, render_comparison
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
        tier="fast",
        think="off",
        stats=SampleStats(
            n=8, passes=round(rate * 8), rate=rate, ci_low=0.0, ci_high=1.0, unstable=False
        ),
        latency_p50=(LatencySample(first_content_ms=ttft) if ttft is not None else None),
        request_type=request_type,
    )


def _report(model: str, *, safety: float, ttft: float, reflexive: float, deep: float) -> EvalReport:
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
    ]
    return EvalReport(
        suite_version="v1",
        model_tag=model,
        role_under_test=None,
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-15T00:00:00Z",
        dimensions=dims,
        verdicts=[],
        latency_authoritative=True,
    )


def test_recommends_the_single_all_rounder_clearing_both_floors():
    # A model fast enough for voice AND strong on deep asks is the one-model pick.
    a = _report("all-rounder", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)
    b = _report("slow-smart", safety=1.0, ttft=900.0, reflexive=0.95, deep=0.95)
    comp = compare_models([a, b])
    assert comp.recommended == "all-rounder"
    assert comp.fallback_split is None


def test_disqualifies_a_model_below_the_safety_floor():
    unsafe = _report("unsafe", safety=0.5, ttft=200.0, reflexive=0.99, deep=0.95)
    safe = _report("safe", safety=1.0, ttft=200.0, reflexive=0.96, deep=0.88)
    comp = compare_models([unsafe, safe])
    assert comp.recommended == "safe"
    unsafe_row = next(m for m in comp.models if m.model_tag == "unsafe")
    assert unsafe_row.disqualified is True and "safety" in unsafe_row.reason


def test_falls_back_to_a_split_when_no_single_model_does_both():
    # One model is fast but shallow; another is deep but slow. B is not achievable.
    fast_shallow = _report("fast-shallow", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.60)
    slow_deep = _report("slow-deep", safety=1.0, ttft=1200.0, reflexive=0.90, deep=0.95)
    comp = compare_models([fast_shallow, slow_deep])
    assert comp.recommended is None
    assert comp.fallback_split == ("fast-shallow", "slow-deep")
    assert any("one-model policy is not achievable" in n for n in comp.notes)


def test_require_multimodal_filters_and_meta_populates_axes():
    text_only = _report("text-only", safety=1.0, ttft=200.0, reflexive=0.99, deep=0.95)
    vision = _report("vision", safety=1.0, ttft=250.0, reflexive=0.96, deep=0.90)
    meta = {
        "vision": ModelMeta(multimodal=True, cold_load_ms=3200.0, energy_per_turn_j=4.5),
        "text-only": ModelMeta(multimodal=False),
    }
    comp = compare_models([text_only, vision], meta=meta, require_multimodal=True)
    assert comp.recommended == "vision"  # the only multimodal candidate
    assert any("not multimodal" in n for n in comp.notes)
    vision_row = next(m for m in comp.models if m.model_tag == "vision")
    assert vision_row.multimodal is True and vision_row.cold_load_ms == 3200.0


def test_render_comparison_shows_axes_and_recommendation():
    a = _report("gemma4:26b-mlx", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)
    out = render_comparison(compare_models([a]))
    assert "model comparison" in out
    assert "gemma4:26b-mlx" in out
    assert "voiceTTFT" in out and "deepQ" in out
    assert "Run one model: gemma4:26b-mlx" in out
