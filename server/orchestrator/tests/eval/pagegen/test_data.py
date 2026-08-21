# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the comparison.json loader."""

from pathlib import Path

from orchestrator.eval.pagegen.data import load_comparison

COMPARISON = Path("eval/baselines/v1/comparison.json")


def test_load_comparison_reads_twelve_rows():
    rows = load_comparison(COMPARISON)
    assert len(rows) == 12
    by_tag = {r.model_tag: r for r in rows}
    assert by_tag["gemma4:31b-mlx"].recommended_tier == "quality"
    assert by_tag["gemma4:31b-mlx"].safety == 100.0
    assert by_tag["gemma4:12b-mlx"].disqualified is not None
    assert by_tag["muse-glimmer:30b-mlx"].multimodal is True
    assert {r.family for r in rows} == {"Gemma", "Qwen", "Ornith", "Nemotron", "Muse", "BTL"}
