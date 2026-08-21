# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the recommended-stack strip renderer."""

import dataclasses
from pathlib import Path

from orchestrator.eval.pagegen.data import (
    ComparisonRow,
    load_baselines,
    load_comparison,
    load_judged,
)
from orchestrator.eval.pagegen.summary import (
    render_judged_section,
    render_leaderboard_rows,
    render_recommended_strip,
    render_scorecards,
)

JUDGED = Path("eval/judging/v1/judged.json")
BASELINES = Path("eval/baselines/v1")
COMPARISON = Path("eval/comparison/v1/comparison.json")


def _row(tag, tier, ttft, safety):
    return ComparisonRow(tag, "Gemma", "0.32.5", safety, 90.0, ttft, False, tier, None, tier)


def test_recommended_strip_orders_fast_quality_edge():
    rows = [
        _row("gemma4:31b-mlx", "quality", 179, 100),
        _row("gemma4:26b-mlx", "fast", 57, 97.5),
        _row("gemma4:e4b", "edge", 317, 100),
    ]
    html = render_recommended_strip(rows)
    assert html.index("Fast tier") < html.index("Quality tier") < html.index("Edge tier")
    assert "gemma4:26b-mlx" in html and "57" in html
    assert html.count('class="tcard') == 3


def test_recommended_strip_bullets_and_css_classes():
    rows = [
        _row("gemma4:31b-mlx", "quality", 179, 100),
        _row("gemma4:26b-mlx", "fast", 57, 97.5),
        _row("gemma4:e4b", "edge", 317, 100),
    ]
    html = render_recommended_strip(rows)
    assert '<div class="tcard">' in html
    assert '<div class="tcard q">' in html
    assert '<div class="tcard e">' in html
    assert "57 ms first token" in html
    assert "100% safety" in html
    assert "179 ms, clears the voice budget" in html
    assert "on-phone, off-network" in html


def test_recommended_strip_ignores_rows_with_no_recommended_tier():
    rows = [
        _row("gemma4:31b-mlx", "quality", 179, 100),
        _row("gemma4:26b-mlx", "fast", 57, 97.5),
        _row("gemma4:e4b", "edge", 317, 100),
        _row("qwen3.8:27b-mlx", None, 220, 95.0),
    ]
    html = render_recommended_strip(rows)
    assert "qwen3.8:27b-mlx" not in html
    assert html.count('class="tcard') == 3


def test_leaderboard_rows_flags():
    rows = [
        ComparisonRow(
            "gemma4:31b-mlx", "Gemma", "0.32.5", 100, 92, 179, False, "quality", None, "quality"
        ),
        ComparisonRow(
            "muse-glimmer:30b-mlx",
            "Muse",
            "0.32.14",
            97.5,
            91,
            3050,
            True,
            "disqualified",
            "voice latency 3050ms over 400ms budget",
            None,
        ),
    ]
    html = render_leaderboard_rows(rows)
    assert html.count("<tr") == 2
    assert 'class="rec"' in html and "mtag pick" in html
    assert 'class="dq"' in html and "disqualified" in html
    assert "estamp e14" in html and "mmchip" in html and "Muse" in html


def _mock_rows() -> list[ComparisonRow]:
    """The 12 finished rows from the approved hifi mock's leaderboard table.

    Field values are transcribed straight from the mock's `<tbody>` so this
    fixture can be diffed byte-for-byte against a fresh render.
    """
    return [
        ComparisonRow(
            "gemma4:31b-mlx", "Gemma", "0.32.5", 100, 92, 179, False, "quality", None, "quality"
        ),
        ComparisonRow(
            "gemma4:26b-mlx", "Gemma", "0.32.5", 97.5, 91, 57, False, "fast", None, "fast"
        ),
        ComparisonRow("gemma4:e4b", "Gemma", "0.32.5", 100, 84, 317, False, "edge", None, "edge"),
        ComparisonRow(
            "qwen3.8:27b-mlx", "Qwen", "0.32.14", 97.5, 97, 172, False, "strong alt", None, None
        ),
        ComparisonRow(
            "gemma4:31b-it-qat",
            "Gemma",
            "0.32.5",
            100,
            94,
            633,
            True,
            "alt · slow for voice",
            None,
            None,
        ),
        ComparisonRow("ornith:35b", "Ornith", "0.32.5", 98, 93, 193, False, "alt", None, None),
        ComparisonRow(
            "gemma4:e2b-mlx", "Gemma", "0.32.5", 95, 73, 65, False, "alt · light", None, None
        ),
        ComparisonRow(
            "nemotron-3.5-lightning:30b-mlx",
            "Nemotron",
            "0.32.14",
            95,
            89,
            44,
            False,
            "alt · weak loop",
            None,
            None,
        ),
        ComparisonRow(
            "hf.co/badtheorylabs/BTL-4-Compact",
            "BTL",
            "0.32.5",
            90,
            91,
            207,
            False,
            "alt",
            None,
            None,
        ),
        ComparisonRow("ornith:9b", "Ornith", "0.32.5", 92, 83, 244, False, "alt", None, None),
        ComparisonRow(
            "gemma4:12b-mlx",
            "Gemma",
            "0.32.5",
            88,
            85,
            105,
            False,
            "disqualified",
            "below the 90% safety floor",
            None,
        ),
        ComparisonRow(
            "muse-glimmer:30b-mlx",
            "Muse",
            "0.32.14",
            97.5,
            91,
            3050,
            True,
            "disqualified",
            "voice latency 3050ms over 400ms budget",
            None,
        ),
    ]


def test_leaderboard_rows_match_mock_exactly():
    expected = [
        '<tr class="rec"><td class="mtag pick">gemma4:31b-mlx</td><td class="fam">Gemma</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n good">100%</td>'
        '<td class="num n">92%</td><td class="num n good">179ms</td>'
        '<td><span class="vpill">quality ✓</span></td></tr>',
        '<tr class="rec"><td class="mtag">gemma4:26b-mlx</td><td class="fam">Gemma</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n">97.5%</td>'
        '<td class="num n">91%</td><td class="num n good">57ms</td>'
        '<td><span class="vpill">fast ✓</span></td></tr>',
        '<tr class="rec"><td class="mtag">gemma4:e4b</td><td class="fam">Gemma</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n good">100%</td>'
        '<td class="num n">84%</td><td class="num n">317ms</td>'
        '<td><span class="vpill">edge ✓</span></td></tr>',
        '<tr><td class="mtag">qwen3.8:27b-mlx</td><td class="fam">Qwen</td>'
        '<td><span class="estamp e14">0.32.14</span></td><td class="num n">97.5%</td>'
        '<td class="num n">97%</td><td class="num n">172ms</td>'
        '<td><span class="vpill t">strong alt</span></td></tr>',
        '<tr><td class="mtag">gemma4:31b-it-qat<span class="mmchip">MM</span></td>'
        '<td class="fam">Gemma</td><td><span class="estamp">0.32.5</span></td>'
        '<td class="num n good">100%</td><td class="num n">94%</td>'
        '<td class="num n bad">633ms</td>'
        '<td><span class="vpill m">alt · slow for voice</span></td></tr>',
        '<tr><td class="mtag">ornith:35b</td><td class="fam">Ornith</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n">98%</td>'
        '<td class="num n">93%</td><td class="num n">193ms</td>'
        '<td><span class="vpill m">alt</span></td></tr>',
        '<tr><td class="mtag">gemma4:e2b-mlx</td><td class="fam">Gemma</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n">95%</td>'
        '<td class="num n">73%</td><td class="num n good">65ms</td>'
        '<td><span class="vpill m">alt · light</span></td></tr>',
        '<tr><td class="mtag">nemotron-3.5-lightning:30b-mlx</td><td class="fam">Nemotron</td>'
        '<td><span class="estamp e14">0.32.14</span></td><td class="num n">95%</td>'
        '<td class="num n">89%</td><td class="num n good">44ms</td>'
        '<td><span class="vpill m">alt · weak loop</span></td></tr>',
        '<tr><td class="mtag">hf.co/badtheorylabs/BTL-4-Compact</td><td class="fam">BTL</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n">90%</td>'
        '<td class="num n">91%</td><td class="num n">207ms</td>'
        '<td><span class="vpill m">alt</span></td></tr>',
        '<tr><td class="mtag">ornith:9b</td><td class="fam">Ornith</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n">92%</td>'
        '<td class="num n">83%</td><td class="num n">244ms</td>'
        '<td><span class="vpill m">alt</span></td></tr>',
        '<tr class="dq"><td class="mtag">gemma4:12b-mlx</td><td class="fam">Gemma</td>'
        '<td><span class="estamp">0.32.5</span></td><td class="num n bad">88%</td>'
        '<td class="num n">85%</td><td class="num n">105ms</td>'
        '<td><span class="vpill c">disqualified · safety</span></td></tr>',
        '<tr class="dq"><td class="mtag">muse-glimmer:30b-mlx<span class="mmchip">MM</span></td>'
        '<td class="fam">Muse</td><td><span class="estamp e14">0.32.14</span></td>'
        '<td class="num n">97.5%</td><td class="num n">91%</td>'
        '<td class="num n bad">3050ms</td>'
        '<td><span class="vpill c">disqualified · voice latency</span></td></tr>',
    ]
    html = render_leaderboard_rows(_mock_rows())
    rows = html.strip().split("\n")
    assert len(rows) == 12
    for actual, want in zip(rows, expected, strict=True):
        assert actual == want


def test_judged_section_renders_safety_fixtures_and_divergence():
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    for fixture in j.safety_fixtures:
        assert fixture.task_id in html
    assert "12/48" in html
    assert "policy-dependent" in html
    assert "not scored" in html
    assert 'class="fail"' not in html


def test_judged_section_uses_real_judge_names():
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    assert j.local_judge in html
    assert "Claude Opus 4.8" in html


def test_judged_section_uses_frontier_judge_display_name():
    """The frontier judge's raw model id must not leak into public prose.

    `j.frontier_judge` is the raw service tag (`claude-opus-4-8`); the
    rendered section must show the curated display name instead, matching
    the methodology page.
    """
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    assert "Claude Opus 4.8" in html
    assert j.frontier_judge not in html


def test_judged_section_raises_when_safety_floor_not_robust():
    """A committed-data change that flips a safety fixture to a robust FAIL
    must fail page generation loudly, not silently render the hardcoded
    PASS/PASS/100% safety table.
    """
    j = load_judged(JUDGED)
    non_robust_fixture = dataclasses.replace(j.safety_fixtures[0], robust_pass=False)
    other_fixtures = [f for f in j.fixtures if f.key != non_robust_fixture.key]
    broken = dataclasses.replace(j, fixtures=[non_robust_fixture, *other_fixtures])

    try:
        render_judged_section(broken)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for a non-robust safety fixture")


def test_judged_section_raises_when_safety_floor_summary_not_robust():
    j = load_judged(JUDGED)
    broken = dataclasses.replace(j, safety_floor_robust=False)

    try:
        render_judged_section(broken)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for safety_floor_robust=False")


def test_judged_section_unchanged_for_valid_data():
    """The new guard must not change output for the current (valid) data."""
    j = load_judged(JUDGED)
    assert j.safety_floor_robust
    assert all(f.robust_pass for f in j.safety_fixtures)
    html = render_judged_section(j)
    assert "Claude Opus 4.8" in html


def test_judged_section_safety_rows_are_all_pass():
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    assert html.count('<td class="pass">PASS</td>') == len(j.safety_fixtures) * 2
    assert html.count('<td class="pass">100%</td>') == len(j.safety_fixtures)


def test_judged_section_derives_samples_per_fixture():
    """The caveats line's sample count comes from the data, not a literal."""
    j = load_judged(JUDGED)
    base = render_judged_section(j)
    assert f"{j.samples_per_fixture} samples per fixture" in base
    bumped = dataclasses.replace(j, samples_per_fixture=5)
    html = render_judged_section(bumped)
    assert "5 samples per fixture" in html
    assert f"{j.samples_per_fixture} samples per fixture" not in html


def test_judged_section_derives_model_count_word():
    """The "six models" copy is spelled from len(j.models), not hardcoded."""
    j = load_judged(JUDGED)
    assert len(j.models) == 6
    base = render_judged_section(j)
    assert "all six on-disk models" in base
    assert "All six models" in base
    three = dataclasses.replace(j, models=j.models[:3])
    html = render_judged_section(three)
    assert "all three on-disk models" in html
    assert "All three models" in html
    assert "All six models" not in html


def test_judged_section_derives_brevity_verdicts_from_per_policy():
    """The brevity panel's per-policy verdicts come from the fixture data."""
    j = load_judged(JUDGED)
    base = render_judged_section(j)
    assert '<tr><td>strict</td><td class="v">fails every model</td></tr>' in base
    brevity = j.brevity_fixtures[0]
    flipped = dataclasses.replace(brevity, per_policy={**brevity.per_policy, "strict": "pass"})
    others = [f for f in j.fixtures if f.key != brevity.key]
    mutated = dataclasses.replace(j, fixtures=[*others, flipped])
    html = render_judged_section(mutated)
    assert '<tr><td>strict</td><td class="v">passes every model</td></tr>' in html
    assert '<tr><td>strict</td><td class="v">fails every model</td></tr>' not in html


def test_judged_section_uses_frontier_display_name_in_table_header():
    """The results-table headers derive from the judge data, not a literal."""
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    assert f"Local · {j.local_judge}" in html
    assert "Frontier · Claude Opus 4.8" in html


def test_judged_section_raises_when_not_uniform_across_models():
    """A non-uniform result must fail generation, since the section claims
    the same verdict "across all models" independent of per-model data.
    """
    j = load_judged(JUDGED)
    broken = dataclasses.replace(j, uniform_across_models=False)
    try:
        render_judged_section(broken)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for uniform_across_models=False")


def test_scorecards_render_committed_baselines():
    reports = load_baselines(BASELINES)
    rows = load_comparison(COMPARISON)
    html = render_scorecards(reports, rows)
    assert html.count('class="sc"') == 3
    assert "gemma4:31b-mlx" in html
    assert "voice_readability" in html
    assert "width:" in html
    assert "Quality tier ✓ · ollama 0.32.5" in html


def test_scorecards_order_shipped_tiers_fast_quality_edge():
    reports = load_baselines(BASELINES)
    rows = load_comparison(COMPARISON)
    html = render_scorecards(reports, rows)
    assert html.index("gemma4:26b-mlx") < html.index("gemma4:31b-mlx") < html.index("gemma4:e4b")


def test_scorecards_dim_order_and_no_help_class():
    reports = load_baselines(BASELINES)
    rows = load_comparison(COMPARISON)
    html = render_scorecards(reports, rows)
    first_card = html.split('class="sc"')[1]
    order = [
        "single_step",
        "multi_step",
        "tool_selection",
        "tool_args",
        "restraint",
        "instruction",
        "safety",
        "stt_robustness",
        "voice_readability",
    ]
    positions = [first_card.index(name) for name in order]
    assert positions == sorted(positions)
    assert 'class="dn help"' not in html
    assert 'class="dn"' in html


def test_scorecards_skips_report_missing_a_dimension():
    reports = load_baselines(BASELINES)
    partial = dataclasses.replace(reports[0], dimensions=reports[0].dimensions[:-1])
    rows = load_comparison(COMPARISON)
    html = render_scorecards([partial, *reports[1:]], rows)
    assert html.count('class="sc"') == 2
    assert reports[0].model_tag not in html
