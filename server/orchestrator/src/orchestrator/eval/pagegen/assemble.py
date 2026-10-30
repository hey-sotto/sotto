# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Assembles the full model-evaluations summary page from its slots."""

from pathlib import Path

from orchestrator.eval.pagegen.data import (
    load_baselines,
    load_comparison,
    load_judged,
)
from orchestrator.eval.pagegen.methodology import (
    render_dimension_cards,
    render_judged_methodology,
    render_latency_card,
    render_recommendation_rule,
    render_tuning_note,
    render_verdict_logic_rows,
)
from orchestrator.eval.pagegen.summary import (
    engine_versions,
    render_engine_rows,
    render_judged_section,
    render_leaderboard_head,
    render_leaderboard_notes,
    render_leaderboard_rows,
    render_recommended_strip,
    render_scorecards,
)


def _fill_slots(template: str, slots: dict[str, str]) -> str:
    """Substitute each `<!-- SLOT:name -->` marker with its rendered fragment.

    Arguments:
        template: The raw template HTML, containing one or more
            `<!-- SLOT:name -->` markers.
        slots: A mapping of slot name to the HTML fragment that replaces it.

    Returns:
        The template with every slot in `slots` substituted.

    Raises:
        ValueError: If any `<!-- SLOT:name -->` marker remains unfilled
            after substitution.
    """
    html = template
    for name, fragment in slots.items():
        html = html.replace(f"<!-- SLOT:{name} -->", fragment)

    leftover = [line for line in html.splitlines() if "<!-- SLOT:" in line]
    if leftover:
        raise ValueError(f"unfilled slot markers remain: {leftover}")

    return html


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

    template = (templates_dir / "evaluations.html").read_text(encoding="utf-8")

    slots = {
        "recommended_strip": render_recommended_strip(comparison),
        "leaderboard_head": render_leaderboard_head(comparison),
        "leaderboard_rows": render_leaderboard_rows(comparison),
        "leaderboard_notes": render_leaderboard_notes(),
        "engine_rows": render_engine_rows(comparison),
        "engines": " / ".join(engine_versions(comparison)),
        "model_count": str(len(comparison.rows)),
        "judged_section": render_judged_section(judged),
        "scorecards": render_scorecards(reports, comparison),
    }

    return _fill_slots(template, slots)


def render_methodology_html(data_dir: Path, templates_dir: Path) -> str:
    """Render the full evaluations methodology page.

    Loads the committed judged artifact and comparison, renders each of the methodology
    page's slots (the dimension cards read their example prompts directly
    from the taskset files by task_id), and substitutes them into the
    `evaluations_methodology.html` template.

    Arguments:
        data_dir: Path to the committed eval data directory (for example
            ``eval``), holding ``judging/v1/judged.json`` and
            ``comparison/v1/comparison.json``.
        templates_dir: Path to the pagegen templates directory, holding
            ``evaluations_methodology.html``.

    Returns:
        The full rendered HTML page.

    Raises:
        ValueError: If any `<!-- SLOT:name -->` marker remains unfilled
            after substitution.
    """
    judged = load_judged(data_dir / "judging" / "v1" / "judged.json")
    comparison = load_comparison(data_dir / "comparison" / "v1" / "comparison.json")

    template = (templates_dir / "evaluations_methodology.html").read_text(encoding="utf-8")

    slots = {
        "dimension_cards": render_dimension_cards(),
        "verdict_logic_rows": render_verdict_logic_rows(),
        "recommendation_rule": render_recommendation_rule(comparison),
        # The template puts this slot on the same line as the next section's
        # opening tag on purpose, so an empty note leaves the page byte-identical.
        "tuning_note": render_tuning_note(comparison),
        "latency_card": render_latency_card(),
        "judged_methodology": render_judged_methodology(judged),
    }

    return _fill_slots(template, slots)


def generate(data_dir: Path, out_dir: Path, templates_dir: Path | None = None) -> list[Path]:
    """Render and write both evaluation pages.

    Arguments:
        data_dir: Path to the committed eval data directory (for example
            ``eval``), holding ``comparison/v1/comparison.json``,
            ``judging/v1/judged.json``, and ``baselines/v1``.
        out_dir: Directory to write the rendered pages into (for example the
            repo's ``docs/`` directory).
        templates_dir: Path to the pagegen templates directory. Defaults to
            the package's own ``templates`` directory.

    Returns:
        The two written file paths: ``out_dir / "evaluations.html"`` and
        ``out_dir / "evaluations-methodology.html"``.
    """
    if templates_dir is None:
        templates_dir = Path(__file__).parent / "templates"

    summary_html = render_summary_html(data_dir, templates_dir)
    methodology_html = render_methodology_html(data_dir, templates_dir)

    summary_path = out_dir / "evaluations.html"
    methodology_path = out_dir / "evaluations-methodology.html"

    summary_path.write_text(summary_html, encoding="utf-8")
    methodology_path.write_text(methodology_html, encoding="utf-8")

    return [summary_path, methodology_path]
