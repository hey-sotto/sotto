# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Assembles the full model-evaluations summary page from its slots."""

from pathlib import Path

from orchestrator.eval.pagegen.data import load_baselines, load_comparison, load_judged
from orchestrator.eval.pagegen.summary import (
    render_judged_section,
    render_leaderboard_rows,
    render_recommended_strip,
    render_scorecards,
)


def render_summary_html(data_dir: Path, templates_dir: Path) -> str:
    """Render the full evaluations summary page.

    Loads the committed comparison, judged, and baseline artifacts, renders
    each of the summary page's slots, and substitutes them into the
    `evaluations.html` template.

    Arguments:
        data_dir: Path to the committed eval data directory (for example
            ``eval``), holding ``comparison/v1/comparison.json``,
            ``judging/v1/judged.json``, and ``baselines/v1``.
        templates_dir: Path to the pagegen templates directory, holding
            ``evaluations.html``.

    Returns:
        The full rendered HTML page.

    Raises:
        ValueError: If any `<!-- SLOT:name -->` marker remains unfilled
            after substitution.
    """
    comparison = load_comparison(data_dir / "comparison" / "v1" / "comparison.json")
    judged = load_judged(data_dir / "judging" / "v1" / "judged.json")
    reports = load_baselines(data_dir / "baselines" / "v1")

    template = (templates_dir / "evaluations.html").read_text()

    slots = {
        "recommended_strip": render_recommended_strip(comparison),
        "leaderboard_rows": render_leaderboard_rows(comparison),
        "judged_section": render_judged_section(judged),
        "scorecards": render_scorecards(reports, comparison),
    }

    html = template
    for name, fragment in slots.items():
        html = html.replace(f"<!-- SLOT:{name} -->", fragment)

    leftover = [line for line in html.splitlines() if "<!-- SLOT:" in line]
    if leftover:
        raise ValueError(f"unfilled slot markers remain: {leftover}")

    return html
