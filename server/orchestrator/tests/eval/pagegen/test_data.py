# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the comparison.json loader."""

from pathlib import Path

from orchestrator.eval.pagegen.data import (
    Outcome,
    dimension_label,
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
    r = judge_rubric(TASKSETS, "factual_correctness", "sky_blue_rayleigh")
    assert "Rayleigh" in r
