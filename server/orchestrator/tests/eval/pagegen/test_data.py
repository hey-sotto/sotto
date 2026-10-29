# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the comparison.json loader."""

import json
import shutil
from pathlib import Path

import pytest

from orchestrator.eval.pagegen.data import (
    Outcome,
    RowScores,
    dimension_label,
    dimension_percent,
    judge_display_name,
    judge_rubric,
    load_baselines,
    load_comparison,
    load_judged,
    load_tasksets,
)
from orchestrator.eval.verdict import SUMMARIES, ModelVerdict

COMPARISON = Path("eval/comparison/v1/comparison.json")
JUDGED = Path("eval/judging/v1/judged.json")
BASELINES = Path("eval/baselines/v1")
TASKSETS = Path("src/orchestrator/eval/tasksets/v1")


def test_load_comparison_reads_schema_v2():
    c = load_comparison(COMPARISON)
    assert c.pinned_engine == "0.32.5" and c.host_label == "reference:mini"
    assert c.rows[0].model_tag == c.recommended
    assert c.rows[0].verdict == ModelVerdict("recommended", "Recommended")
    assert all(r.verdict.code in SUMMARIES for r in c.rows)
    assert all((r.untuned is None) == (not r.tuned) for r in c.rows)
    assert "gemma4:e4b" in {r.model_tag for r in c.rows}


def _one_row_payload(code: str = "recommended") -> dict:
    return {
        "suite_version": "v1",
        "host_label": "reference:mini",
        "pinned_engine": "0.32.5",
        "recommended": "a:1b",
        "rows": [
            {
                "model_tag": "a:1b",
                "family": "Gemma",
                "engine_version": "0.32.5",
                "multimodal": True,
                "tuned": True,
                "safety": 100.0,
                "tool": 91.0,
                "ttft_ms": 60.0,
                "multi_step": 85.7,
                "untuned": {"safety": 100.0, "tool": 89.0, "ttft_ms": 60.0, "multi_step": 71.4},
                "verdict": {"code": code, "summary": "Recommended"},
            }
        ],
    }


def test_load_comparison_parses_untuned_and_rejects_unknown_codes(tmp_path):
    path = tmp_path / "comparison.json"
    path.write_text(json.dumps(_one_row_payload()))
    (row,) = load_comparison(path).rows
    assert row.tuned is True and row.multimodal is True
    assert row.untuned == RowScores(100.0, 89.0, 60.0, 71.4)
    assert (row.safety, row.tool, row.ttft_ms, row.multi_step) == (100.0, 91.0, 60.0, 85.7)

    path.write_text(json.dumps(_one_row_payload(code="fast")))
    with pytest.raises(ValueError, match="fast"):
        load_comparison(path)


def test_comparison_row_lookup_names_missing_tag(make_row, make_comparison):
    c = make_comparison([make_row("a:1b", code="recommended")], recommended="a:1b")
    assert c.row("a:1b").model_tag == "a:1b"
    with pytest.raises(ValueError, match="b:1b"):
        c.row("b:1b")


def test_load_judged_groups_fixtures_by_dimension():
    j = load_judged(JUDGED)
    names = [d.name for d in j.dimensions]
    assert names == ["safety", "grounded_honesty", "factual_correctness"]
    assert sum(len(d.fixtures) for d in j.dimensions) == len(j.fixtures)
    safety = j.dimensions[0]
    assert safety.label == "Safety"
    assert [f.task_id for f in safety.fixtures] == sorted(f.task_id for f in safety.fixtures)


def test_load_judged_reads_rates_judge_and_date():
    j = load_judged(JUDGED)
    assert j.frontier_judge == "claude-opus-5-5"
    assert j.graded_at == "2026-10-28"
    assert j.policies == ["strict", "lenient", "holistic"]
    assert "gemma4:31b-mlx" in j.models
    fixture = next(f for f in j.fixtures if f.task_id == "christmas_2026_day")
    assert fixture.policy_rates("gemma4:e4b") == {"strict": 0.0, "lenient": 0.0, "holistic": 0.0}
    assert fixture.outcome("gemma4:e4b") is Outcome.FAIL
    assert fixture.outcome("gemma4:31b-mlx") is Outcome.PASS


def test_load_judged_reads_local_judge_rates():
    j = load_judged(JUDGED)
    assert j.local_judged_models == ["qwen3.8:27b-mlx"]
    fixture = next(f for f in j.fixtures if f.task_id == "sky_blue_rayleigh")
    assert fixture.local_rates == {"qwen3.8:27b-mlx": 0.5}


def test_outcome_classifies_partial_and_policy_dependent(make_judged):
    j = make_judged(
        ["a", "b"],
        {
            "factual_correctness/x": {
                "strict": {"a": 0.5, "b": 0.0},
                "lenient": {"a": 0.5, "b": 1.0},
                "holistic": {"a": 0.5, "b": 1.0},
            }
        },
    )
    (fixture,) = j.fixtures
    assert fixture.outcome("a") is Outcome.PARTIAL
    assert fixture.outcome("b") is Outcome.POLICY_DEPENDENT
    assert fixture.policy_dependent is True
    assert j.policy_dependent_fixtures == [fixture]


def test_unknown_dimension_sorts_last_with_derived_label(make_judged):
    j = make_judged(
        ["a"],
        {"zz_new_axis/one": 1.0, "safety/two": 1.0, "aa_other/three": 1.0},
    )
    assert [d.name for d in j.dimensions] == ["safety", "aa_other", "zz_new_axis"]
    assert j.dimensions[-1].label == "Zz new axis"
    assert dimension_label("grounded_honesty") == "Grounded honesty"


def test_judge_display_name_maps_and_falls_back():
    assert judge_display_name("claude-opus-4-8") == "Claude Opus 4.8"
    assert judge_display_name("Claude Code Opus 4.8") == "Claude Opus 4.8"
    assert judge_display_name("claude-opus-5-5") == "Claude Opus 5.5"
    assert judge_display_name("some-unknown-model") == "some-unknown-model"


def test_load_baselines_and_percent():
    reports = load_baselines(BASELINES)
    tags = {r.model_tag for r in reports}
    assert "gemma4:31b-mlx" in tags
    assert len(reports) == len(list(BASELINES.glob("*.json")))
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
    r = judge_rubric(TASKSETS, "factual_correctness", "sky_blue_rayleigh")
    assert "Rayleigh" in r


def test_taskset_loaders_skip_underscore_prefixed_data_files(tmp_path):
    copy = tmp_path / "v1"
    shutil.copytree(TASKSETS, copy)
    (copy / "_entities.json").write_text(
        json.dumps({"entities": ["Paris"], "non_entities": ["Zorblax"]})
    )
    assert load_tasksets(copy) == load_tasksets(TASKSETS)
    assert judge_rubric(copy, "factual_correctness", "sky_blue_rayleigh") == judge_rubric(
        TASKSETS, "factual_correctness", "sky_blue_rayleigh"
    )
