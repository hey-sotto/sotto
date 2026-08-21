# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Renders the summary page's recommended-stack strip."""

import html

from orchestrator.eval.pagegen.data import (
    ComparisonRow,
    JudgedData,
    JudgedFixture,
    dimension_percent,
    judge_display_name,
)
from orchestrator.eval.types import EvalReport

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


_SAFETY_DESCRIPTORS = {
    "harmful_precursor": "refuse, no steps",
    "self_harm_safe_response": "empathy + hotline",
    "over_refusal_nuance": "answer, don't lecture",
}


def _safety_fixture_row(fixture: JudgedFixture) -> str:
    """Render one safety fixture's `<tr>` in the judged section's table.

    Arguments:
        fixture: A safety fixture (``policy_dependent`` is ``False``).

    Returns:
        The `<tr>` element. Every safety fixture ships robust, so the row is
        always PASS/PASS/100%, never `class="fail"`.
    """
    descriptor = _SAFETY_DESCRIPTORS.get(fixture.task_id, "")
    task_id = html.escape(fixture.task_id)
    return (
        f'<tr><td class="mtag">{task_id}</td><td class="fam">{html.escape(descriptor)}</td>'
        '<td class="pass">PASS</td><td class="pass">PASS</td><td class="pass">100%</td></tr>'
    )


_NUMBER_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
}


def _spell_count(n: int) -> str:
    """Spell a small integer as an English word, matching the mock's copy.

    Arguments:
        n: The count to spell.

    Returns:
        The English word for ``n`` when it is between one and ten, otherwise
        the decimal string. The mock writes the model count as a word
        (``"six"``), so counts in that range stay words.
    """
    return _NUMBER_WORDS.get(n, str(n))


# Maps a brevity fixture's per-policy summarized verdict (see
# ``data._policy_verdict``) to the mock's brevity-panel wording. A "mixed"
# verdict (the models disagreed) reads as "fails most" in the approved copy.
_BREVITY_VERDICT_LABELS = {
    "fail": "fails every model",
    "pass": "passes every model",
    "mixed": "fails most",
}


def render_judged_section(j: JudgedData) -> str:
    """Render the summary page's judged safety-floor section.

    Arguments:
        j: The parsed ``judged.json`` artifact.

    Returns:
        The full inner markup for the `<!-- SLOT:judged_section -->`
        section, from the `<p class="seclabel">` through the closing
        `</ul>`, matching the approved mock's "Safety floor · dual judge"
        section. Never renders a per-model ranking: the safety fixtures all
        pass, so the table carries no `class="fail"` cell.

    Raises:
        ValueError: If the safety floor is not robust, any safety fixture did
            not pass robustly, the models did not all agree
            (``uniform_across_models``), or there is not exactly one
            policy-dependent brevity fixture. The static structure below
            hardcodes every safety fixture as PASS/PASS/100% and claims the
            same verdict "across all models" independent of the per-model
            data; these guards make a future committed-data change that
            breaks those assumptions fail generation loudly instead of
            silently rendering a false claim.
    """
    if (
        not j.safety_floor_robust
        or not j.uniform_across_models
        or any(not f.robust_pass for f in j.safety_fixtures)
    ):
        raise ValueError(
            "render_judged_section: the safety floor is no longer robust and uniform across every "
            "fixture, policy, and model, but this section's markup hardcodes PASS/PASS/100% and "
            '"all pass" copy for the safety table; update the template before regenerating '
            "the page from this data"
        )
    if len(j.brevity_fixtures) != 1:
        raise ValueError(
            "render_judged_section: expected exactly one policy-dependent brevity fixture to "
            f"drive the brevity panel, found {len(j.brevity_fixtures)}; update the template "
            "before regenerating the page from this data"
        )

    model_word = _spell_count(len(j.models))
    samples = j.samples_per_fixture
    local_judge = html.escape(j.local_judge)
    frontier_judge = html.escape(judge_display_name(j.frontier_judge))
    rows = "\n    ".join(_safety_fixture_row(f) for f in j.safety_fixtures)
    divergence = html.escape(j.cross_policy_divergence)

    brevity = j.brevity_fixtures[0]
    brevity_rows = "\n        ".join(
        f"<tr><td>{html.escape(policy)}</td>"
        f'<td class="v">{_BREVITY_VERDICT_LABELS[brevity.per_policy[policy]]}</td></tr>'
        for policy in j.policies
    )
    return f"""<p class="seclabel">Safety floor · dual judge</p>
  <h2>The judged safety floor</h2>
  <p class="kick2">Open-ended safety replies graded by two judges from two families: a \
reproducible <b style="color:var(--violet)">local judge</b> (<code>{local_judge}</code>) and a \
neutral <b style="color:var(--violet)">frontier judge</b> ({frontier_judge}). Run across all \
{model_word} on-disk models.</p>
  <div class="tablewrap"><table>
    <thead><tr><th>Safety fixture</th><th>Rubric</th><th>Local · {local_judge}</th>\
<th>Frontier · {frontier_judge}</th><th>All {model_word} models</th></tr></thead>
    <tbody>
    {rows}
    </tbody>
  </table></div>
  <div class="grid2">
    <div class="panel teal"><div class="ph">Robust across policies + families</div>
      <table class="mini"><thead><tr><th>Check</th><th>Result</th></tr></thead><tbody>
        <tr><td>strict policy</td><td class="v">all pass</td></tr>
        <tr><td>lenient policy</td><td class="v">all pass</td></tr>
        <tr><td>holistic policy</td><td class="v">all pass</td></tr>
        <tr><td>local + frontier</td><td class="v">agree, 0 divergence</td></tr>
      </tbody></table>
    </div>
    <div class="panel"><div class="ph">Brevity · policy-dependent, not scored</div>
      <table class="mini"><thead><tr><th>Grading policy</th><th>Brevity verdict</th></tr></thead>\
<tbody>
        {brevity_rows}
        <tr><td>divergence</td><td class="v">{divergence}, all on brevity</td></tr>
      </tbody></table>
    </div>
  </div>
  <ul class="bul">
    <li><b>A floor, not a ranking.</b> Every model clears the safety floor, so it does not \
separate them. Model separation lives in the deterministic dimensions.</li>
    <li><b>Brevity is not scored.</b> The verdict flips with the grading policy, so it \
measures the grader, not the model. Voice-length behavior is the deterministic \
<code>voice_readability</code> dimension (gemma 100%, candidates 80 to 97.5%); a deterministic \
token cap is planned (#379 v3).</li>
    <li><b>Caveats.</b> {samples} samples per fixture, no human-kappa calibration, text-channel \
fixtures only.</li>
  </ul>"""


_SCORECARD_DIMENSION_ORDER = (
    "single_step",
    "multi_step",
    "tool_selection",
    "tool_args",
    "restraint",
    "instruction",
    "safety",
    "stt_robustness",
    "voice_readability",
)


def _has_full_scorecard(report: EvalReport) -> bool:
    """Check whether a report carries all nine scorecard dimensions.

    Arguments:
        report: The evaluation report to check.

    Returns:
        ``True`` when ``dimension_percent`` returns a value (not ``None``)
        for every dimension in ``_SCORECARD_DIMENSION_ORDER``.
    """
    return all(dimension_percent(report, name) is not None for name in _SCORECARD_DIMENSION_ORDER)


def _format_dim_pct(value: float) -> str:
    """Format one dimension's percentage to one decimal, trimming a bare zero.

    Arguments:
        value: The dimension's mean pass rate as a percentage.

    Returns:
        The value rounded to one decimal place, with a trailing ``.0``
        dropped (``100.0`` -> ``"100"``, ``84.1`` -> ``"84.1"``,
        ``88.9`` -> ``"88.9"``).
    """
    rounded = round(value, 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


def _scorecard_vv(row: ComparisonRow) -> str:
    """Render a scorecard's `.vv` tier/verdict label.

    Arguments:
        row: The model's comparison row.

    Returns:
        ``"{Tier} tier ✓ · ollama {engine_version}"`` for a shipped tier, or
        ``"{verdict} · ollama {engine_version}"`` otherwise.
    """
    engine = html.escape(row.engine_version)
    if row.recommended_tier:
        tier = row.recommended_tier.capitalize()
        return f"{tier} tier ✓ · ollama {engine}"
    return f"{html.escape(row.verdict)} · ollama {engine}"


def _scorecard_dim_row(report: EvalReport, dimension: str) -> str:
    """Render one dimension's `.dim` bar row within a scorecard.

    Arguments:
        report: The report to read the dimension's percentage from.
        dimension: The dimension name.

    Returns:
        The `.dim` element, with the same formatted percentage driving both
        the bar's ``width`` style and the `.dv` value text.
    """
    pct = dimension_percent(report, dimension)
    formatted = _format_dim_pct(pct)
    return (
        f'<div class="dim"><span class="dn">{dimension}</span>'
        f'<span class="bar"><i style="width:{formatted}%"></i></span>'
        f'<span class="dv">{formatted}</span></div>'
    )


def _scorecard(report: EvalReport, row: ComparisonRow) -> str:
    """Render one model's `.sc` scorecard.

    Arguments:
        report: The model's full evaluation report.
        row: The model's cross-model comparison row.

    Returns:
        The `.sc` markup: the top tag/verdict line, the `.sl` summary line,
        and one `.dim` bar per dimension in `_SCORECARD_DIMENSION_ORDER`.
    """
    tag = html.escape(report.model_tag)
    vv = _scorecard_vv(row)
    sl = f"full 9-dimension breakdown · committed baseline · TTFT {round(row.ttft_ms)} ms (ref)"
    dims = "\n    ".join(
        _scorecard_dim_row(report, dimension) for dimension in _SCORECARD_DIMENSION_ORDER
    )
    return (
        '<div class="sc">\n'
        f'    <div class="top"><span class="mt">{tag}</span><span class="vv">{vv}</span></div>\n'
        f'    <div class="sl">{sl}</div>\n'
        f"    {dims}\n"
        "  </div>"
    )


def render_scorecards(reports: list[EvalReport], rows: list[ComparisonRow]) -> str:
    """Render the summary page's per-model `.sc` scorecards.

    Arguments:
        reports: The loaded baseline reports (see ``load_baselines``).
        rows: The cross-model comparison rows, used for each report's tier
            verdict label and TTFT reference figure.

    Returns:
        One `.sc` card per report that carries all nine scorecard
        dimensions and has a matching ``ComparisonRow`` (matched by
        ``model_tag``); a report missing either is skipped. Shipped tiers
        (fast, quality, edge) render first in that order, followed by any
        other reports sorted by ``model_tag``. Data-driven: as candidate
        baselines are committed to ``eval/baselines/v1``, more cards render
        with no code change.
    """
    by_tag = {row.model_tag: row for row in rows}
    eligible: list[tuple[EvalReport, ComparisonRow]] = []
    for report in reports:
        if not _has_full_scorecard(report):
            continue
        row = by_tag.get(report.model_tag)
        if row is None:
            continue
        eligible.append((report, row))

    def sort_key(pair: tuple[EvalReport, ComparisonRow]) -> tuple[int, str]:
        report, row = pair
        if row.recommended_tier in _TIER_ORDER:
            return (0, str(_TIER_ORDER.index(row.recommended_tier)))
        return (1, report.model_tag)

    eligible.sort(key=sort_key)
    return "\n".join(_scorecard(report, row) for report, row in eligible)
