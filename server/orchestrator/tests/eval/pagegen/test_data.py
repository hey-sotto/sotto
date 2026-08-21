# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the comparison.json loader."""

from pathlib import Path

from orchestrator.eval.pagegen.data import load_comparison, load_judged

COMPARISON = Path("eval/baselines/v1/comparison.json")
JUDGED = Path("eval/judging/v1/judged.json")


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
