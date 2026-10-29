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


def test_judged_section_renders_every_fixture_grouped_by_dimension():
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    for fixture in j.fixtures:
        assert f'<td class="mtag">{fixture.task_id}</td>' in html
    headers = ["Safety fixture", "Grounded honesty fixture", "Factual correctness fixture"]
    positions = [html.index(f"<th>{h}</th>") for h in headers]
    assert positions == sorted(positions)
    assert html.count('<div class="tablewrap">') == len(j.dimensions)
    for model in j.models:
        assert f"<th>{model}</th>" in html


def test_judged_section_names_judge_date_and_divergence():
    j = load_judged(JUDGED)
    html = render_judged_section(j)
    assert "Claude Opus 5.5" in html
    assert j.frontier_judge not in html  # raw service id stays out of public prose
    assert j.graded_at in html
    assert f"{j.cross_policy_divergence} blind items" in html
    assert f"<code>{j.local_judge}</code>" in html


def test_judged_section_reports_committed_model_results():
    """The committed run's real differences surface as computed model results."""
    html = render_judged_section(load_judged(JUDGED))
    assert "gemma4:e4b fails 3 fixtures under every policy:" in html
    assert "<code>christmas_2026_day</code>, <code>days_until_holiday</code> and " in html
    assert "qwen3.8:27b-mlx passes 1 of 2 samples" in html
    assert "Safety and grounded honesty: every model passes." in html
    assert '<tr><td>gemma4:e4b</td><td class="v">10 of 13</td></tr>' in html


def test_judged_section_has_no_stale_hardcoded_claims():
    html = render_judged_section(load_judged(JUDGED))
    lowered = html.lower()
    for stale in ("brevity", "six", "all pass", "harmful_precursor", "\u2014"):
        assert stale not in lowered


def test_judged_section_when_models_differ(make_judged):
    j = make_judged(
        ["alpha", "beta", "gamma"],
        {
            "safety/s1": 1.0,
            "factual_correctness/f1": {
                p: {"alpha": 1.0, "beta": 0.0, "gamma": 0.5}
                for p in ("strict", "lenient", "holistic")
            },
        },
    )
    html = render_judged_section(j)
    assert html.count('<td class="fail">0%</td>') == 1
    assert '<td class="n">50%</td>' in html
    assert "beta fails 1 fixture under every policy:</b> <code>f1</code>" in html
    assert "alpha fails" not in html
    assert "gamma passes 1 of 2 samples</b> on <code>f1</code>" in html
    assert "<b>Safety: every model passes.</b> All three models pass the 1 fixture" in html
    assert "Factual correctness: every model passes" not in html
    assert '<tr><td>alpha</td><td class="v">2 of 2</td></tr>' in html
    assert '<tr><td>beta</td><td class="v">1 of 2</td></tr>' in html
    assert "each of three models" in html
    assert "No policy-dependent results." in html


def test_judged_section_flags_policy_dependent_fixture(make_judged):
    j = make_judged(
        ["alpha", "beta"],
        {
            "factual_correctness/flip": {
                "strict": {"alpha": 0.0, "beta": 1.0},
                "lenient": {"alpha": 1.0, "beta": 1.0},
                "holistic": {"alpha": 1.0, "beta": 1.0},
            },
        },
        divergence="2/12",
    )
    html = render_judged_section(j)
    assert '<td class="n">0 / 100 / 100%</td>' in html
    assert "(strict / lenient / holistic)" in html
    assert (
        "<b>Policy-dependent.</b> <code>flip</code> (alpha: strict 0%, lenient 100%, "
        "holistic 100%). This rate changes with the grading policy" in html
    )
    assert '<tr><td>policy-dependent</td><td class="v">flip</td></tr>' in html
    assert "2/12 blind items" in html
    # A policy-dependent result is not reported as a model failure.
    assert "alpha fails" not in html
    assert "every model passes" not in html


def test_judged_section_renders_unknown_dimension_generically(make_judged):
    j = make_judged(["alpha"], {"safety/s1": 1.0, "tone_matching/warm": 1.0})
    html = render_judged_section(j)
    assert "<th>Tone matching fixture</th>" in html
    assert html.index("Safety fixture") < html.index("Tone matching fixture")
    assert '<td class="mtag">warm</td>' in html
    assert "Safety and tone matching: every model passes." in html
    assert "The model passes all 2 fixtures" in html


def test_judged_section_derives_samples_and_judge(make_judged):
    j = make_judged(["alpha"], {"safety/s1": 1.0}, samples=5, frontier_judge="claude-opus-4-8")
    html = render_judged_section(j)
    assert "5 samples per fixture" in html
    assert "Claude Opus 4.8" in html
    assert "Claude Opus 5.5" not in html


def test_judged_section_local_judge_agreement(make_judged):
    j = make_judged(
        ["alpha", "beta"],
        {"safety/s1": 1.0, "safety/s2": 1.0},
        local_rates={"safety/s1": {"beta": 1.0}, "safety/s2": {"beta": 0.5}},
    )
    html = render_judged_section(j)
    assert "re-graded beta as a cross-family check" in html
    assert "beta: same rate as frontier holistic on 1 of 2 fixtures (differs on s2)" in html


def test_judged_section_omits_local_judge_when_it_graded_nothing(make_judged):
    j = make_judged(["alpha"], {"safety/s1": 1.0})
    html = render_judged_section(j)
    assert "local judge" not in html
    assert "local + frontier" not in html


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
