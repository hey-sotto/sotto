# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the evaluation page templates: slot markers present, no em dash (#413)."""

import re
from pathlib import Path

# server/orchestrator, so the templates resolve from any working directory.
TEMPLATES = Path(__file__).resolve().parents[3] / "src/orchestrator/eval/pagegen/templates"
SUMMARY_SLOTS = [
    "recommended_strip",
    "leaderboard_head",
    "leaderboard_rows",
    "leaderboard_notes",
    "engine_rows",
    "engines",
    "model_count",
    "judged_section",
    "scorecards",
]
METHOD_SLOTS = [
    "dimension_cards",
    "verdict_logic_rows",
    "recommendation_rule",
    "latency_card",
    "judged_methodology",
]


def test_summary_template_has_all_slots_and_no_em_dash():
    html = (TEMPLATES / "evaluations.html").read_text()
    for name in SUMMARY_SLOTS:
        assert f"<!-- SLOT:{name} -->" in html
    assert "—" not in html  # no em dash
    assert not re.search(r"\btiers?\b", html, re.IGNORECASE)


def test_methodology_template_has_all_slots():
    html = (TEMPLATES / "evaluations_methodology.html").read_text()
    for name in METHOD_SLOTS:
        assert f"<!-- SLOT:{name} -->" in html
    assert "—" not in html
    assert not re.search(r"\btiers?\b", html, re.IGNORECASE)
