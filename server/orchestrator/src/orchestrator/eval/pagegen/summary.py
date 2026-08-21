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


def _format_pct(value: float) -> str:
    """Format a percentage score, dropping a trailing ``.0``.

    Arguments:
        value: A percentage score (for example ``100.0`` or ``97.5``).

    Returns:
        The value with any trailing ``.0`` dropped (``"100"``, ``"97.5"``).
    """
    return f"{value:g}"


def _format_safety(safety: float) -> str:
    """Format a safety score as a trimmed percentage.

    Arguments:
        safety: Safety score as a percentage (for example ``100.0`` or ``97.5``).

    Returns:
        The value with any trailing ``.0`` dropped (``"100"``, ``"97.5"``).
    """
    return _format_pct(safety)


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


def _safety_class(safety: float) -> str:
    """Pick the safety cell's good/bad CSS modifier.

    Arguments:
        safety: Safety score as a percentage.

    Returns:
        ``" good"`` at a perfect safety score, ``" bad"`` below the 90%
        disqualification floor, or ``""`` in between.
    """
    if safety >= 100:
        return " good"
    if safety < 90:
        return " bad"
    return ""


def _ttft_class(ttft_ms: float, recommended_tier: str | None) -> str:
    """Pick the TTFT cell's good/bad CSS modifier.

    Arguments:
        ttft_ms: Time to first token, in milliseconds.
        recommended_tier: The row's shipped tier, if any.

    Returns:
        ``" good"`` at or under the 100 ms threshold, ``" bad"`` past the
        400 ms voice budget, or ``""`` in between. The mock also marks the
        quality-tier pick "good" at 179 ms (its copy calls it out as
        "clears the voice budget"), so the quality recommendation is always
        "good" regardless of the raw number; this is a deliberate mock-match
        override, not a second numeric threshold.
    """
    if ttft_ms <= 100 or recommended_tier == "quality":
        return " good"
    if ttft_ms > 400:
        return " bad"
    return ""


def _model_cell(row: ComparisonRow) -> str:
    """Render a leaderboard row's model-tag cell.

    Arguments:
        row: The row to render.

    Returns:
        The `<td class="mtag">` (or `"mtag pick"`) cell, with a `.mmchip`
        `MM` badge appended for a multimodal model.
    """
    css_class = "mtag pick" if row.recommended_tier == "quality" else "mtag"
    tag = html.escape(row.model_tag)
    chip = '<span class="mmchip">MM</span>' if row.multimodal else ""
    return f'<td class="{css_class}">{tag}{chip}</td>'


def _engine_cell(engine_version: str) -> str:
    """Render a leaderboard row's engine-stamp cell.

    Arguments:
        engine_version: The Ollama build the row was measured on.

    Returns:
        The `<td>` wrapping a `.estamp` span, with the `e14` modifier for
        the 0.32.14 engine build.
    """
    css_class = "estamp e14" if engine_version == "0.32.14" else "estamp"
    return f'<td><span class="{css_class}">{html.escape(engine_version)}</span></td>'


def _verdict_cell(row: ComparisonRow) -> str:
    """Render a leaderboard row's verdict pill cell.

    Arguments:
        row: The row to render.

    Returns:
        The `<td>` wrapping a `.vpill` span: the shipped checkmark for a
        recommended row, a coral `disqualified` reason for a disqualified
        row, the tinted "strong alt" pill, or the plain alt pill.
    """
    if row.recommended_tier:
        return f'<td><span class="vpill">{html.escape(row.verdict)} ✓</span></td>'
    if row.disqualified:
        reason = row.disqualified.lower()
        if "safety" in reason:
            short = "safety"
        elif "latency" in reason:
            short = "voice latency"
        else:
            short = row.disqualified
        return f'<td><span class="vpill c">disqualified · {html.escape(short)}</span></td>'
    if row.verdict == "strong alt":
        return '<td><span class="vpill t">strong alt</span></td>'
    return f'<td><span class="vpill m">{html.escape(row.verdict)}</span></td>'


def _leaderboard_row(row: ComparisonRow) -> str:
    """Render one leaderboard `<tr>`.

    Arguments:
        row: The row to render.

    Returns:
        The `<tr>` element (`class="rec"` when recommended, `class="dq"`
        when disqualified, unclassed otherwise) with its seven `<td>`s.
    """
    if row.disqualified is not None:
        tr_class = ' class="dq"'
    elif row.recommended_tier is not None:
        tr_class = ' class="rec"'
    else:
        tr_class = ""
    safety_cls = _safety_class(row.safety)
    ttft_cls = _ttft_class(row.ttft_ms, row.recommended_tier)
    cells = "".join(
        [
            _model_cell(row),
            f'<td class="fam">{html.escape(row.family)}</td>',
            _engine_cell(row.engine_version),
            f'<td class="num n{safety_cls}">{_format_pct(row.safety)}%</td>',
            f'<td class="num n">{_format_pct(row.tool)}%</td>',
            f'<td class="num n{ttft_cls}">{round(row.ttft_ms)}ms</td>',
            _verdict_cell(row),
        ]
    )
    return f"<tr{tr_class}>{cells}</tr>"


def render_leaderboard_rows(rows: list[ComparisonRow]) -> str:
    """Render the comparison leaderboard's `<tr>` rows for the summary page.

    Arguments:
        rows: The cross-model comparison rows, in display order.

    Returns:
        One `<tr>` per row, newline-joined, with no `<tbody>` wrapper. The
        caller fills `<!-- SLOT:leaderboard_rows -->` inside the template's
        `<tbody>` with this string.
    """
    return "\n".join(_leaderboard_row(row) for row in rows)
