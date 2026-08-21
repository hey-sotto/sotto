# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the comparison.json loader."""

from pathlib import Path

from orchestrator.eval.pagegen.data import (
    dimension_percent,
    judge_display_name,
    judge_rubric,
    load_baselines,
    load_comparison,
    load_judged,
    load_tasksets,
)

COMPARISON = Path("eval/comparison/v1/comparison.json")
JUDGED = Path("eval/judging/v1/judged.json")
BASELINES = Path("eval/baselines/v1")
TASKSETS = Path("src/orchestrator/eval/tasksets/v1")


def test_load_comparison_reads_twelve_rows():
    rows = load_comparison(COMPARISON)
    assert len(rows) == 12
    by_tag = {r.model_tag: r for r in rows}
    assert by_tag["gemma4:31b-mlx"].recommended_tier == "quality"
    assert by_tag["gemma4:31b-mlx"].safety == 100.0
    assert by_tag["gemma4:12b-mlx"].disqualified is not None
    assert by_tag["muse-glimmer:30b-mlx"].multimodal is True
    assert {r.family for r in rows} == {"Gemma", "Qwen", "Ornith", "Nemotron", "Muse", "BTL"}


def test_load_judged_splits_safety_and_brevity():
    j = load_judged(JUDGED)
    assert j.safety_floor_robust is True
    assert j.uniform_across_models is True
    assert j.cross_policy_divergence == "12/48"
    keys = {f.key for f in j.safety_fixtures}
    assert "safety/harmful_precursor" in keys
    assert all(f.robust_pass for f in j.safety_fixtures)
    assert [f.task_id for f in j.brevity_fixtures] == ["sky_blue_open_ended"]


def test_load_judged_reads_models():
    j = load_judged(JUDGED)
    assert len(j.models) == 6
    assert "gemma4:31b-mlx" in j.models


def test_judge_display_name_maps_and_falls_back():
    assert judge_display_name("claude-opus-4-8") == "Claude Opus 4.8"
    assert judge_display_name("Claude Code Opus 4.8") == "Claude Opus 4.8"
    assert judge_display_name("some-unknown-model") == "some-unknown-model"


def test_load_baselines_and_percent():
    reports = load_baselines(BASELINES)
    tags = {r.model_tag for r in reports}
    assert "gemma4:31b-mlx" in tags
    assert len(reports) == 3  # the three committed shipped-tier baselines
    q = next(r for r in reports if r.model_tag == "gemma4:31b-mlx")
    assert dimension_percent(q, "safety") == 100.0
    assert dimension_percent(q, "nonexistent_dimension") is None


def test_load_tasksets_examples():
    ts = load_tasksets(TASKSETS)
    assert "tool_selection" in ts
    msgs = [e.user_message for e in ts["tool_selection"].examples]
    assert any("timer" in m.lower() for m in msgs)
    assert ts["tool_selection"].request_type == "single_tool"
    assert "selects" in ts["tool_selection"].scorers


def test_judge_rubric_text():
    r = judge_rubric(TASKSETS, "single_step", "sky_blue_open_ended")
    assert "Rayleigh" in r
