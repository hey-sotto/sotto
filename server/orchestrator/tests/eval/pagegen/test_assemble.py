# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for assembling the full evaluations summary page."""

from pathlib import Path

from orchestrator.eval.pagegen.assemble import render_methodology_html, render_summary_html

TEMPLATES = Path("src/orchestrator/eval/pagegen/templates")


def test_summary_html_has_no_unfilled_slots_and_key_content():
    html = render_summary_html(Path("eval"), TEMPLATES)
    assert "<!-- SLOT:" not in html
    assert "gemma4:31b-mlx" in html
    assert "12/48" in html
    assert "—" not in html  # no em dash


def test_methodology_html_has_no_unfilled_slots_and_key_content():
    html = render_methodology_html(Path("eval"), TEMPLATES)
    assert "<!-- SLOT:" not in html
    assert "Rayleigh" in html
    assert "tool_selection" in html
    assert "—" not in html  # no em dash
