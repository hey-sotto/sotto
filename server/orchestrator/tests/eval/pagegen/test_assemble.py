# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for assembling the full evaluations summary page."""

import json
import re
from pathlib import Path

from orchestrator.eval.pagegen.assemble import (
    generate,
    render_methodology_html,
    render_summary_html,
)
from orchestrator.eval.pagegen.data import load_comparison, load_judged

# server/orchestrator, so the committed data resolves from any working directory.
ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "eval"
TEMPLATES = ROOT / "src/orchestrator/eval/pagegen/templates"
FORBIDDEN = [
    re.compile(r"\btiers?\b", re.I),
    re.compile(r"routing", re.I),
    re.compile(r"\bAuto\b"),
    re.compile(r"\bDefault\b"),
    re.compile(r"sotto-(auto|fast|quality|local)"),
]


def test_summary_html_has_no_unfilled_slots_and_key_content():
    html = render_summary_html(DATA, TEMPLATES)
    assert "<!-- SLOT:" not in html
    assert "gemma4:31b-mlx" in html
    judged = load_judged(DATA / "judging/v1/judged.json")
    assert f"{judged.cross_policy_divergence} blind items" in html
    assert "—" not in html  # no em dash


def test_summary_page_has_no_tier_vocabulary():
    page = render_summary_html(DATA, TEMPLATES)
    assert [p.pattern for p in FORBIDDEN if p.search(page)] == []


def test_summary_page_counts_the_measured_models():
    n = len(load_comparison(DATA / "comparison/v1/comparison.json").rows)
    page = render_summary_html(DATA, TEMPLATES)
    assert f"{n} models run through" in page and f"The full field · {n} models" in page


def test_methodology_html_has_no_unfilled_slots_and_key_content():
    html = render_methodology_html(DATA, TEMPLATES)
    assert "<!-- SLOT:" not in html
    assert "Rayleigh" in html
    assert "tool_selection" in html
    assert 'id="verdict-rules"' in html
    assert "—" not in html  # no em dash


def test_methodology_page_has_no_tier_vocabulary():
    page = render_methodology_html(DATA, TEMPLATES)
    assert [p.pattern for p in FORBIDDEN if p.search(page)] == []


def test_generate_writes_both_pages(tmp_path):
    paths = generate(DATA, tmp_path, TEMPLATES)
    names = {p.name for p in paths}
    assert names == {"evaluations.html", "evaluations-methodology.html"}
    for p in paths:
        assert "<!-- SLOT:" not in p.read_text()


def test_tuning_note_sits_between_the_recommendation_and_the_dimensions(tmp_path):
    comparison_dir = tmp_path / "comparison" / "v1"
    comparison_dir.mkdir(parents=True)
    data = json.loads((DATA / "comparison/v1/comparison.json").read_text())
    data["rows"][0]["tuned"] = True
    data["rows"][0]["untuned"] = {
        "safety": 100.0,
        "tool": 80.0,
        "multi_step": 60.0,
        "ttft_ms": 120.0,
    }
    (comparison_dir / "comparison.json").write_text(json.dumps(data))
    (tmp_path / "judging").symlink_to(DATA / "judging")

    page = render_methodology_html(tmp_path, TEMPLATES)

    assert (
        page.index("How the recommended model")
        < page.index("Tuned and untuned scores")
        < page.index("What each metric tests")
    )
