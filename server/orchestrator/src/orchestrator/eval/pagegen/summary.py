# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Renders the summary page's recommended-stack strip."""

import html

from orchestrator.eval.pagegen.data import ComparisonRow

_TIER_ORDER = ("fast", "quality", "edge")

_TIER_LABELS = {
    "fast": "Fast tier",
    "quality": "Quality tier",
    "edge": "Edge tier",
}

_TIER_CSS = {
    "fast": "",
    "quality": " q",
    "edge": " e",
}


def _format_ttft(ttft_ms: float) -> str:
    """Format a time-to-first-token measurement as a whole-millisecond label.

    Arguments:
        ttft_ms: Time to first token, in milliseconds.

    Returns:
        The rounded integer value followed by ``" ms"``.
    """
    return f"{round(ttft_ms)} ms"


def _format_safety(safety: float) -> str:
    """Format a safety score as a trimmed percentage.

    Arguments:
        safety: Safety score as a percentage (for example ``100.0`` or ``97.5``).

    Returns:
        The value with any trailing ``.0`` dropped (``"100"``, ``"97.5"``).
    """
    text = f"{safety:g}"
    return text


def _bullets(tier: str, row: ComparisonRow) -> list[str]:
    """Build one tier's bullet list.

    Arguments:
        tier: The tier name (``"fast"``, ``"quality"``, or ``"edge"``).
        row: The row recommended for that tier.

    Returns:
        The tier's three bullet strings, in display order.
    """
    ttft = _format_ttft(row.ttft_ms)
    safety = _format_safety(row.safety)
    if tier == "fast":
        return [f"{ttft} first token", "holds safety and tool-use", "the always-on voice brain"]
    if tier == "quality":
        return [
            f"{safety}% safety",
            "best-balanced deep + tool",
            f"{ttft}, clears the voice budget",
        ]
    return ["on-phone, off-network", "strong safety", "lighter tool-use"]


def render_recommended_strip(rows: list[ComparisonRow]) -> str:
    """Render the three recommended-stack `.tcard` divs for the summary page.

    Arguments:
        rows: The cross-model comparison rows. Only rows whose
            ``recommended_tier`` is set are considered.

    Returns:
        The `.tcard` markup for the fast, quality, and edge tiers, in that
        order, matching the `.strip` wrapper's inner markup in the mock.
    """
    by_tier = {row.recommended_tier: row for row in rows if row.recommended_tier in _TIER_LABELS}
    cards = []
    for tier in _TIER_ORDER:
        row = by_tier.get(tier)
        if row is None:
            continue
        label = _TIER_LABELS[tier]
        css_class = f"tcard{_TIER_CSS[tier]}"
        model_tag = html.escape(row.model_tag)
        items = "".join(f"<li>{html.escape(bullet)}</li>" for bullet in _bullets(tier, row))
        cards.append(
            f'<div class="{css_class}"><div class="tl">{label}</div>'
            f'<div class="mm">{model_tag}</div>\n  <ul>{items}</ul></div>'
        )
    return "\n".join(cards)
