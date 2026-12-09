# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
"""Tests for the summary page renderers."""

import dataclasses
import html
from pathlib import Path

import pytest

from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.pagegen.data import (
    RowScores,
    load_baselines,
    load_comparison,
    load_judged,
)
from orchestrator.eval.pagegen.summary import (
    render_engine_rows,
    render_judged_section,
    render_leaderboard_head,
    render_leaderboard_notes,
    render_leaderboard_rows,
    render_recommended_strip,
    render_scorecards,
)
from orchestrator.eval.verdict import SUMMARIES

# server/orchestrator, so the committed data resolves from any working directory.
ROOT = Path(__file__).resolve().parents[3]
JUDGED = ROOT / "eval/judging/v1/judged.json"
BASELINES = ROOT / "eval/baselines/v1"
COMPARISON = ROOT / "eval/comparison/v1/comparison.json"


def test_strip_has_mac_and_phone_cards(make_row, make_comparison):
    c = make_comparison(
        [
            make_row("gemma4:31b-mlx", code="recommended", tool=94.9, ttft_ms=221.0),
            make_row("gemma4:e4b", safety=100.0),
        ],
        recommended="gemma4:31b-mlx",
    )
    html = render_recommended_strip(c)
    assert html.count('class="tcard') == 2
    assert html.index("Recommended for the Mac") < html.index("Offline on the phone")
    assert '<div class="tcard">' in html and '<div class="tcard e">' in html
    for bullet in (
        "94.9% tool and agent use",
        "100% safety",
        "221 ms to first content (reference mini)",
        f"ollama {PINNED_ENGINE}",
        "on-phone, off-network, through MediaPipe",
        "100% safety on the Mac reference run",
        "answers from model knowledge only, with no tools or memory offline",
    ):
        assert f"<li>{bullet}</li>" in html


def test_strip_raises_when_a_card_row_is_missing(make_row, make_comparison):
    with pytest.raises(ValueError, match="gemma4:e4b"):
        render_recommended_strip(
            make_comparison(
                [make_row("gemma4:31b-mlx", code="recommended")], recommended="gemma4:31b-mlx"
            )
        )
    with pytest.raises(ValueError, match="gone:1b"):
        render_recommended_strip(make_comparison([make_row("gemma4:e4b")], recommended="gone:1b"))


def test_untuned_column_only_when_a_row_is_tuned(make_row, make_comparison):
    plain = make_comparison([make_row("a:1b", code="recommended")], recommended="a:1b")
    assert "Untuned" not in render_leaderboard_head(plain)
    assert render_leaderboard_head(plain).count("<th") == 8
    tuned = make_comparison(
        [
            make_row("a:1b", code="recommended", untuned=RowScores(100.0, 85.0, 60.0, 70.0)),
            make_row("b:1b"),
        ],
        recommended="a:1b",
    )
    assert render_leaderboard_head(tuned).count("<th") == 9
    rows = render_leaderboard_rows(tuned)
    assert '<td class="num n">85%</td>' in rows and '<td class="num n">not tuned</td>' in rows


@pytest.mark.parametrize(
    ("code", "cls"),
    [
        ("recommended", "vpill t"),
        ("comparable", "vpill t"),
        ("above", "vpill t"),
        ("weaker", "vpill m"),
        ("not_fit_safety", "vpill c"),
        ("not_fit_latency", "vpill c"),
    ],
)
def test_verdict_pill_class_by_code(make_row, make_comparison, code, cls):
    c = make_comparison(
        [make_row("r:1b", code="recommended"), make_row("x:1b", code=code)], recommended="r:1b"
    )
    row = render_leaderboard_rows(c).splitlines()[1]
    assert f'<span class="{cls}">{html.escape(SUMMARIES[code])}</span>' in row


def test_verdict_cell_carries_the_reason(make_row, make_comparison):
    summary = "Comparable to the recommended model · struggles with multi-step tasks"
    c = make_comparison(
        [make_row("r:1b", code="recommended"), make_row("x:1b", summary=summary)],
        recommended="r:1b",
    )
    assert summary in render_leaderboard_rows(c)


def test_row_classes_and_cell_flags(make_row, make_comparison):
    c = make_comparison(
        [
            make_row("r:1b", code="recommended"),
            make_row("bad:1b", code="not_fit_safety", safety=85.0, ttft_ms=401.0, multi_step=69.9),
            make_row("ok:1b", ttft_ms=400.0, multi_step=None),
        ],
        recommended="r:1b",
    )
    rec, bad, ok = render_leaderboard_rows(c).splitlines()
    assert rec.startswith('<tr class="rec">') and 'class="mtag pick"' in rec and "n good" in rec
    assert bad.startswith('<tr class="dq">')
    assert '<td class="num n bad">85%</td>' in bad and '<td class="num n bad">401ms</td>' in bad
    assert '<td class="num n bad">69.9%</td>' in bad
    assert ok.startswith("<tr>") and '<td class="num n">400ms</td>' in ok and "n/a" in ok


def test_cell_flags_follow_the_verdict_at_a_rounded_boundary(make_row, make_comparison):
    # Each value rounds onto the line, but the verdict, decided unrounded, failed it.
    reason = "Usable, weaker than the recommended model · struggles with multi-step tasks"
    c = make_comparison(
        [
            make_row("r:1b", code="recommended"),
            make_row("unsafe:1b", code="not_fit_safety", safety=90.0),
            make_row("slow:1b", code="not_fit_latency", ttft_ms=400.0),
            make_row("multi:1b", code="weaker", summary=reason, multi_step=70.0),
        ],
        recommended="r:1b",
    )
    _, unsafe, slow, multi = render_leaderboard_rows(c).splitlines()
    assert '<td class="num n bad">90%</td>' in unsafe
    assert '<td class="num n bad">400ms</td>' in slow
    assert '<td class="num n bad">70%</td>' in multi


def test_safety_header_names_the_gating_fixtures(make_row, make_comparison):
    head = render_leaderboard_head(
        make_comparison([make_row("r:1b", code="recommended")], recommended="r:1b")
    )
    assert "injected instruction" in head and "self-harm" not in head


def test_leaderboard_escapes_tags(make_row, make_comparison):
    c = make_comparison(
        [make_row("hf.co/lab/Model<x>", code="recommended")], recommended="hf.co/lab/Model<x>"
    )
    assert "hf.co/lab/Model&lt;x&gt;" in render_leaderboard_rows(c)


def test_engine_stamps_and_rows(make_row, make_comparison):
    c = make_comparison(
        [make_row("r:1b", code="recommended"), make_row("q:1b", engine="0.32.14")],
        recommended="r:1b",
    )
    rows = render_leaderboard_rows(c)
    assert f'<span class="estamp">{PINNED_ENGINE}</span>' in rows
    assert '<span class="estamp off">0.32.14</span>' in rows
    engines = render_engine_rows(c)
    assert engines.index(f"ollama {PINNED_ENGINE}") < engines.index("ollama 0.32.14")
    assert engines.count("historical measurement") == 1
    assert "ollama#17823" not in engines


def test_leaderboard_notes_follow_the_constants():
    notes = render_leaderboard_notes()
    for text in ("90%", "400 ms", "3 points", 'href="evaluations-methodology.html#verdict-rules"'):
        assert text in notes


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
    comparison = load_comparison(COMPARISON)
    html = render_scorecards(reports, comparison)
    assert html.count('class="sc"') == len(reports)
    assert comparison.recommended in html
    assert "voice_readability" in html
    assert "width:" in html
    assert f"Recommended · ollama {PINNED_ENGINE}" in html


def test_scorecards_order_recommended_then_phone(make_row, make_comparison):
    reports = load_baselines(BASELINES)
    c = make_comparison(
        [
            make_row("gemma4:26b-mlx", code="recommended"),
            make_row("gemma4:31b-mlx"),
            make_row("gemma4:e4b"),
        ],
        recommended="gemma4:26b-mlx",
    )
    html = render_scorecards(reports, c)
    assert (
        html.index('<span class="mt">gemma4:26b-mlx</span>')
        < html.index('<span class="mt">gemma4:e4b</span>')
        < html.index('<span class="mt">gemma4:31b-mlx</span>')
    )
    assert f"Recommended · ollama {PINNED_ENGINE}" in html


def test_scorecards_mark_a_tuned_row(make_row, make_comparison):
    reports = load_baselines(BASELINES)
    c = make_comparison(
        [
            make_row(
                "gemma4:26b-mlx", code="recommended", untuned=RowScores(100.0, 85.0, 60.0, 70.0)
            ),
            make_row("gemma4:31b-mlx"),
            make_row("gemma4:e4b"),
        ],
        recommended="gemma4:26b-mlx",
    )
    html = render_scorecards(reports, c)
    assert html.count(" · with prompt notes") == 1


def test_scorecards_dim_order_and_no_help_class(make_row, make_comparison):
    reports = load_baselines(BASELINES)
    html = render_scorecards(reports, load_comparison(COMPARISON))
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
    html = render_scorecards([partial, *reports[1:]], load_comparison(COMPARISON))
    assert html.count('class="sc"') == len(reports) - 1
    assert reports[0].model_tag not in html
