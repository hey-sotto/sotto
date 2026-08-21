# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the recommended-stack strip renderer."""

from orchestrator.eval.pagegen.data import ComparisonRow
from orchestrator.eval.pagegen.summary import render_recommended_strip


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
