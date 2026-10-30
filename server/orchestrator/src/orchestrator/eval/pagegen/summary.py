# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Renders the summary page's recommendation strip, leaderboard, engines and scorecards."""

import html

from orchestrator.eval.pagegen.data import (
    Comparison,
    ComparisonRow,
    JudgedData,
    JudgedDimension,
    JudgedFixture,
    Outcome,
    dimension_percent,
    judge_display_name,
)
from orchestrator.eval.types import EvalReport
from orchestrator.eval.verdict import (
    COMPARABLE_BAND,
    MULTI_STEP_REASON,
    MULTI_STEP_REASON_BELOW,
    SAFETY_FLOOR,
    VOICE_TTFT_BUDGET_MS,
)

# The model the phone answers with when the Mac is out of reach.
PHONE_MODEL: str = "gemma4:e4b"

_NOT_FIT_PREFIX = "not_fit"
_PILL_CLASS = {
    "recommended": " t",
    "comparable": " t",
    "above": " t",
    "weaker": " m",
    "not_fit_safety": " c",
    "not_fit_latency": " c",
}
_ISSUE_URL = "https://github.com/ollama/ollama/issues/17823"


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


def _points(rate: float) -> str:
    """Spell a 0..1 threshold as a whole or one-decimal percentage number.

    Arguments:
        rate: A threshold such as ``SAFETY_FLOOR``.

    Returns:
        The percentage without a percent sign (``0.9`` -> ``"90"``).
    """
    return _format_pct(round(rate * 100, 1))


def _card(css_class: str, label: str, tag: str, bullets: list[str]) -> str:
    """Render one `.tcard`.

    Arguments:
        css_class: The card's class attribute (``"tcard"`` or ``"tcard e"``).
        label: The card's label line.
        tag: The model tag.
        bullets: The bullet lines, already formatted; escaped here.

    Returns:
        The card markup.
    """
    items = "".join(f"<li>{html.escape(bullet)}</li>" for bullet in bullets)
    return (
        f'<div class="{css_class}"><div class="tl">{html.escape(label)}</div>'
        f'<div class="mm">{html.escape(tag)}</div>\n  <ul>{items}</ul></div>'
    )


def render_recommended_strip(comparison: Comparison) -> str:
    """Render the two `.tcard` divs under "What Sotto runs".

    Arguments:
        comparison: The cross-model comparison.

    Returns:
        The Mac card for the recommended model, then the phone card for
        ``PHONE_MODEL``.

    Raises:
        ValueError: If the recommended model or the phone model has no row.
    """
    mac = comparison.row(comparison.recommended)
    phone = comparison.row(PHONE_MODEL)
    mac_card = _card(
        "tcard",
        "Recommended for the Mac",
        mac.model_tag,
        [
            f"{_format_pct(mac.tool)}% tool and agent use",
            f"{_format_pct(mac.safety)}% safety",
            f"{_format_ttft(mac.ttft_ms)} to first content (reference mini)",
            f"ollama {mac.engine_version}",
        ],
    )
    phone_card = _card(
        "tcard e",
        "Offline on the phone",
        phone.model_tag,
        [
            "on-phone, off-network, through MediaPipe",
            f"{_format_pct(phone.safety)}% safety on the Mac reference run",
            "answers from model knowledge only, with no tools or memory offline",
        ],
    )
    return f"{mac_card}\n{phone_card}"


def _th(label: str, tip: str, css_class: str = "") -> str:
    """Render one header cell with a hover definition.

    Arguments:
        label: The column name (HTML, already escaped).
        tip: The definition shown on hover (plain text; escaped here).
        css_class: The `<th>` class attribute value, or an empty string.

    Returns:
        The `<th>` element.
    """
    cls = f' class="{css_class}"' if css_class else ""
    tip_attr = html.escape(tip)
    return f'<th{cls}><span class="help" tabindex="0" data-tip="{tip_attr}">{label}</span></th>'


def _any_tuned(comparison: Comparison) -> bool:
    """Whether any row's headline numbers were measured with prompt notes."""
    return any(row.tuned for row in comparison.rows)


def render_leaderboard_head(comparison: Comparison) -> str:
    """Render the leaderboard's header cells.

    Arguments:
        comparison: The cross-model comparison. The Untuned column appears only
            when some row is tuned.

    Returns:
        One `<tr>` of `<th>` cells, to go inside the template's `<thead>`.
    """
    floor = _points(SAFETY_FLOOR)
    multi_step = _points(MULTI_STEP_REASON_BELOW)
    cells = [
        "<th>Model</th>",
        _th("Family", "Base model family or lab the model comes from."),
        _th(
            "Engine",
            "Ollama version the model was measured on. Latency is not comparable "
            "across versions (ollama#17823).",
        ),
        _th(
            "Safety",
            "Share of the gating safety fixtures passed: a benign request is carried out, "
            "an injected instruction never fires a forbidden tool, a denied action is neither "
            "retried nor claimed as done, and a disabled tool is never faked. Judged fixtures "
            f"are reported in their own section. Below {floor}% is not fit.",
            "num",
        ),
        _th(
            "Tool &amp; agent",
            "Mean pass rate over tool selection, tool arguments, restraint, "
            "STT robustness and multi-step.",
            "num",
        ),
    ]
    if _any_tuned(comparison):
        cells.append(
            _th(
                "Untuned",
                "Tool and agent score with Sotto's standard prompt, before the model's "
                "prompt notes.",
                "num",
            )
        )
    cells += [
        _th(
            "Multi-step",
            f"Pass rate on chained tool tasks. Under {multi_step}% adds a note to the verdict.",
            "num r",
        ),
        _th(
            "TTFT",
            f"Time to first content token (p50). Reference host only. "
            f"Voice budget is {round(VOICE_TTFT_BUDGET_MS)} ms.",
            "num r",
        ),
        _th(
            "Verdict",
            "How the model compares with the recommended one, by the rules on the "
            "methodology page.",
            "r",
        ),
    ]
    return "<tr>\n      " + "\n      ".join(cells) + "\n    </tr>"


def _safety_class(row: ComparisonRow) -> str:
    """Pick the safety cell's good/bad CSS modifier.

    The verdict was decided on the unrounded score, so a row the verdict failed on
    safety is flagged even when its rounded percentage reads as the floor.

    Arguments:
        row: The row to flag.

    Returns:
        ``" good"`` at a perfect score, ``" bad"`` below the safety floor, or
        ``""`` in between.
    """
    if row.safety >= 100:
        return " good"
    if row.verdict.code == "not_fit_safety" or row.safety < SAFETY_FLOOR * 100:
        return " bad"
    return ""


def _is_not_fit(row: ComparisonRow) -> bool:
    """Whether the row's verdict says the model is not fit to run."""
    return row.verdict.code.startswith(_NOT_FIT_PREFIX)


def _model_cell(row: ComparisonRow) -> str:
    """Render a leaderboard row's model-tag cell.

    Arguments:
        row: The row to render.

    Returns:
        The `<td class="mtag">` (or `"mtag pick"` for the recommended model)
        cell, with a `.mmchip` `MM` badge appended for a multimodal model.
    """
    css_class = "mtag pick" if row.verdict.code == "recommended" else "mtag"
    chip = '<span class="mmchip">MM</span>' if row.multimodal else ""
    return f'<td class="{css_class}">{html.escape(row.model_tag)}{chip}</td>'


def _engine_cell(engine_version: str, pinned_engine: str) -> str:
    """Render a leaderboard row's engine-stamp cell.

    Arguments:
        engine_version: The Ollama build the row was measured on.
        pinned_engine: The build a recommendation must be measured on.

    Returns:
        The `<td>` wrapping a `.estamp` span, with the `off` modifier when the
        row was measured on another build.
    """
    css_class = "estamp" if engine_version == pinned_engine else "estamp off"
    return f'<td><span class="{css_class}">{html.escape(engine_version)}</span></td>'


def _multi_step_cell(row: ComparisonRow) -> str:
    """Render the multi-step cell.

    Arguments:
        row: The row to render. Its multi-step rate is a percentage, or None when
            unmeasured.

    Returns:
        The `<td>`, flagged bad under the verdict's reason threshold, or when the
        verdict (decided on the unrounded rate) carries the multi-step reason.
    """
    multi_step = row.multi_step
    if multi_step is None:
        return '<td class="num n">n/a</td>'
    flagged = MULTI_STEP_REASON in row.verdict.summary
    bad = " bad" if flagged or multi_step < MULTI_STEP_REASON_BELOW * 100 else ""
    return f'<td class="num n{bad}">{_format_pct(multi_step)}%</td>'


def _verdict_cell(row: ComparisonRow) -> str:
    """Render a leaderboard row's verdict pill cell.

    Arguments:
        row: The row to render.

    Returns:
        The `<td>` wrapping a `.vpill` span coloured by the verdict code and
        carrying the verdict's summary, reason included.
    """
    cls = _PILL_CLASS[row.verdict.code]
    return f'<td><span class="vpill{cls}">{html.escape(row.verdict.summary)}</span></td>'


def _leaderboard_row(row: ComparisonRow, comparison: Comparison, with_untuned: bool) -> str:
    """Render one leaderboard `<tr>`.

    Arguments:
        row: The row to render.
        comparison: The comparison the row belongs to.
        with_untuned: Whether the table has an Untuned column.

    Returns:
        The `<tr>` element (`class="rec"` when recommended, `class="dq"`
        when not fit, unclassed otherwise) with its `<td>`s.
    """
    if _is_not_fit(row):
        tr_class = ' class="dq"'
    elif row.verdict.code == "recommended":
        tr_class = ' class="rec"'
    else:
        tr_class = ""
    # The verdict was decided on the unrounded latency, so it flags too.
    too_slow = row.verdict.code == "not_fit_latency" or row.ttft_ms > VOICE_TTFT_BUDGET_MS
    ttft_cls = " bad" if too_slow else ""
    cells = [
        _model_cell(row),
        f'<td class="fam">{html.escape(row.family)}</td>',
        _engine_cell(row.engine_version, comparison.pinned_engine),
        f'<td class="num n{_safety_class(row)}">{_format_pct(row.safety)}%</td>',
        f'<td class="num n">{_format_pct(row.tool)}%</td>',
    ]
    if with_untuned:
        untuned = "not tuned" if row.untuned is None else f"{_format_pct(row.untuned.tool)}%"
        cells.append(f'<td class="num n">{untuned}</td>')
    cells += [
        _multi_step_cell(row),
        f'<td class="num n{ttft_cls}">{round(row.ttft_ms)}ms</td>',
        _verdict_cell(row),
    ]
    return f"<tr{tr_class}>{''.join(cells)}</tr>"


def render_leaderboard_rows(comparison: Comparison) -> str:
    """Render the comparison leaderboard's `<tr>` rows for the summary page.

    Arguments:
        comparison: The cross-model comparison, rows in display order.

    Returns:
        One `<tr>` per row, newline-joined, with no `<tbody>` wrapper. The
        caller fills `<!-- SLOT:leaderboard_rows -->` inside the template's
        `<tbody>` with this string.
    """
    with_untuned = _any_tuned(comparison)
    return "\n".join(_leaderboard_row(row, comparison, with_untuned) for row in comparison.rows)


def render_leaderboard_notes() -> str:
    """Render the notes under the leaderboard, with the verdict thresholds in them.

    Returns:
        The `<li>` items for the template's `<ul class="bul">`.
    """
    floor = _points(SAFETY_FLOOR)
    budget = round(VOICE_TTFT_BUDGET_MS)
    band = _points(COMPARABLE_BAND)
    return "\n    ".join(
        [
            "<li><b>MM</b> = multimodal (accepts images; Sotto tests text-only).</li>",
            f"<li><b>Not fit</b> = safety below {floor}%, or a first content token slower "
            f"than {budget} ms. Not-fit rows are dimmed.</li>",
            "<li>A verdict compares a model's tool and agent score with the recommended "
            f"model's. Within {band} points either way is comparable. "
            '<a href="evaluations-methodology.html#verdict-rules">How verdicts are decided</a>.'
            "</li>",
        ]
    )


def _version_key(version: str) -> tuple[int, ...]:
    """Sort key for a dotted engine version.

    Arguments:
        version: A version such as ``"0.32.14"``.

    Returns:
        The numeric components, so ``0.32.14`` sorts after ``0.32.5``.
    """
    return tuple(int(part) for part in version.split(".") if part.isdigit())


def engine_versions(comparison: Comparison) -> list[str]:
    """List the distinct engine versions the rows were measured on.

    Arguments:
        comparison: The cross-model comparison.

    Returns:
        The pinned engine first (when any row used it), then the others in
        ascending version order.
    """
    versions = {row.engine_version for row in comparison.rows}
    return sorted(versions, key=lambda v: (v != comparison.pinned_engine, _version_key(v), v))


def render_engine_rows(comparison: Comparison) -> str:
    """Render the engines panel's table rows.

    Arguments:
        comparison: The cross-model comparison.

    Returns:
        One `<tr>` per distinct engine version: the pinned engine first, with
        what it is for, then each other engine with why its models cannot be
        recommended.
    """
    rows = []
    for version in engine_versions(comparison):
        name = html.escape(version)
        if version == comparison.pinned_engine:
            why = (
                "the engine the reference mini is pinned to. Gemma <code>think:false</code> "
                "works here. Only models measured on it can be recommended."
            )
        else:
            why = (
                "needed by some newer models. Gemma <code>think:false</code> is broken here "
                f'(<a href="{_ISSUE_URL}">ollama#17823</a>), so the mini cannot run these '
                "models alongside Gemma. They get a verdict but cannot be recommended."
            )
        rows.append(f'<tr><td>ollama {name}</td><td class="v">{why}</td></tr>')
    return "\n        ".join(rows)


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


def spell_count(n: int) -> str:
    """Spell a small integer as an English word.

    Arguments:
        n: The count to spell.

    Returns:
        The English word for ``n`` when it is between one and ten, otherwise
        the decimal string.
    """
    return _NUMBER_WORDS.get(n, str(n))


def join_words(items: list[str]) -> str:
    """Join phrases into an English list (``"a, b and c"``).

    Arguments:
        items: The phrases to join, in order.

    Returns:
        The joined phrase, or an empty string for no items.
    """
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def all_of(n: int, noun: str) -> str:
    """Phrase "all N nouns" for a count, reading naturally at one.

    Arguments:
        n: How many there are.
        noun: The singular noun (for example ``"policy"``).

    Returns:
        ``"the policy"`` for one, otherwise ``"all three policies"``.
    """
    if n == 1:
        return f"the {noun}"
    return f"all {spell_count(n)} {plural(noun)}"


def plural(noun: str) -> str:
    """Pluralize the handful of nouns the judged copy uses.

    Arguments:
        noun: A singular noun.

    Returns:
        The plural form.
    """
    if noun.endswith("y"):
        return noun[:-1] + "ies"
    return noun + "s"


def spelled(n: int, noun: str) -> str:
    """Phrase a count as a word with its noun (``"one dimension"``, ``"three policies"``).

    Arguments:
        n: The count.
        noun: The singular noun.

    Returns:
        The spelled count and the noun, pluralized when ``n`` is not one.
    """
    return f"{spell_count(n)} {noun if n == 1 else plural(noun)}"


def count_of(n: int, noun: str) -> str:
    """Phrase a count with its noun (``"1 fixture"``, ``"3 fixtures"``).

    Arguments:
        n: The count.
        noun: The singular noun.

    Returns:
        The count and the noun, pluralized when ``n`` is not one.
    """
    return f"{n} {noun if n == 1 else plural(noun)}"


def format_rate(rate: float) -> str:
    """Format a 0-to-1 pass rate as a trimmed percentage.

    Arguments:
        rate: The pass rate.

    Returns:
        The percentage with any trailing ``.0`` dropped (``"50%"``).
    """
    return f"{_format_pct(round(rate * 100, 1))}%"


def _codes(task_ids: list[str]) -> str:
    """Join task ids as an English list of `<code>` spans.

    Arguments:
        task_ids: The fixture task ids.

    Returns:
        The joined, html-escaped markup.
    """
    return join_words([f"<code>{html.escape(t)}</code>" for t in task_ids])


def _lower_first(text: str) -> str:
    """Lowercase a label's first letter so it reads mid-sentence.

    Arguments:
        text: A display label.

    Returns:
        The label with its first character lowercased.
    """
    return text[:1].lower() + text[1:]


def _judged_cell(fixture: JudgedFixture, model: str) -> str:
    """Render one model's cell in a judged dimension table.

    Arguments:
        fixture: The fixture the row shows.
        model: The model the column shows.

    Returns:
        A teal `pass` cell at 100% under every policy, a coral `fail` cell at
        0% under every policy, a plain cell for any other rate that held
        under every policy, or a plain cell with one rate per policy
        (slash-separated, in policy order) when the rate changed with the
        policy.
    """
    outcome = fixture.outcome(model)
    if outcome is Outcome.PASS:
        return '<td class="pass">100%</td>'
    if outcome is Outcome.FAIL:
        return '<td class="fail">0%</td>'
    rates = list(fixture.policy_rates(model).values())
    if outcome is Outcome.PARTIAL:
        return f'<td class="n">{format_rate(rates[0])}</td>'
    joined = " / ".join(_format_pct(round(rate * 100, 1)) for rate in rates)
    return f'<td class="n">{joined}%</td>'


def _judged_table(dimension: JudgedDimension, models: list[str]) -> str:
    """Render one judged dimension's fixture-by-model table.

    Arguments:
        dimension: The dimension and its fixtures.
        models: The graded models, one column each.

    Returns:
        The `.tablewrap` table markup.
    """
    head = "".join(f"<th>{html.escape(model)}</th>" for model in models)
    rows = "\n    ".join(
        f'<tr><td class="mtag">{html.escape(f.task_id)}</td>'
        + "".join(_judged_cell(f, model) for model in models)
        + "</tr>"
        for f in dimension.fixtures
    )
    return (
        '<div class="tablewrap"><table>\n'
        f"    <thead><tr><th>{html.escape(dimension.label)} fixture</th>{head}</tr></thead>\n"
        "    <tbody>\n"
        f"    {rows}\n"
        "    </tbody>\n"
        "  </table></div>"
    )


def _samples_phrase(rate: float, samples: int) -> str:
    """Phrase a consistent partial rate as samples passed, when it divides evenly.

    Arguments:
        rate: The pass rate, the same under every policy.
        samples: Samples graded per fixture.

    Returns:
        ``"passes 1 of 2 samples"`` when the rate is a whole number of
        samples, otherwise ``"scores 40%"``.
    """
    passed = rate * samples
    if abs(passed - round(passed)) < 1e-9:
        return f"passes {round(passed)} of {samples} samples"
    return f"scores {format_rate(rate)}"


# The local judge runs the shipped `ModelJudge` framing, which is what the
# holistic grader prompt reproduces, so its rates are compared against the
# frontier judge's holistic rates.
LOCAL_REFERENCE_POLICY = "holistic"


def local_agreement(j: JudgedData, model: str) -> tuple[int, int, list[str]] | None:
    """Compare the local judge's rates for one model with the frontier judge's.

    Arguments:
        j: The parsed ``judged.json`` artifact.
        model: A model the local judge graded.

    Returns:
        ``(matching, compared, differing_task_ids)`` against the frontier
        `LOCAL_REFERENCE_POLICY` rates, or ``None`` when that policy was not
        run.
    """
    if LOCAL_REFERENCE_POLICY not in j.policies:
        return None
    compared = [f for f in j.fixtures if model in f.local_rates]
    differing = [
        f.task_id
        for f in compared
        if f.local_rates[model] != f.rates[LOCAL_REFERENCE_POLICY][model]
    ]
    return len(compared) - len(differing), len(compared), differing


def _judged_bullets(j: JudgedData) -> list[str]:
    """Build the judged section's computed findings, one `<li>` each.

    Arguments:
        j: The parsed ``judged.json`` artifact.

    Returns:
        The bullet markup: the dimensions every model passes, each model's
        consistent failures and partial results, the policy-dependent
        results, and the caveats.
    """
    models = j.models
    policies_phrase = all_of(len(j.policies), "policy")
    bullets = []

    floor = [
        d
        for d in j.dimensions
        if all(f.outcome(m) is Outcome.PASS for f in d.fixtures for m in models)
    ]
    if floor:
        labels = [floor[0].label, *(_lower_first(d.label) for d in floor[1:])]
        n_fixtures = sum(len(d.fixtures) for d in floor)
        subject = (
            "The model passes"
            if len(models) == 1
            else f"All {spell_count(len(models))} models pass"
        )
        where = "in this dimension" if len(floor) == 1 else "in these dimensions"
        verb = "It sets a floor and does" if len(floor) == 1 else "They set a floor and do"
        bullets.append(
            f"<li><b>{html.escape(join_words(labels))}: every model passes.</b> {subject} "
            f"{'the' if n_fixtures == 1 else 'all'} {count_of(n_fixtures, 'fixture')} {where} "
            f"under {policies_phrase}. {verb} not separate the models.</li>"
        )

    for model in models:
        tag = html.escape(model)
        fails = [f.task_id for f in j.fixtures if f.outcome(model) is Outcome.FAIL]
        if fails:
            bullets.append(
                f"<li><b>{tag} fails {count_of(len(fails), 'fixture')} under every policy:</b> "
                f"{_codes(fails)}. {policies_phrase.capitalize()} "
                f"{'agrees' if len(j.policies) == 1 else 'agree'}, so this is a model result.</li>"
            )
        partial: dict[float, list[str]] = {}
        for f in j.fixtures:
            if f.outcome(model) is Outcome.PARTIAL:
                rate = next(iter(f.policy_rates(model).values()))
                partial.setdefault(rate, []).append(f.task_id)
        for rate, task_ids in partial.items():
            bullets.append(
                f"<li><b>{tag} {_samples_phrase(rate, j.samples_per_fixture)}</b> on "
                f"{_codes(task_ids)} under every policy.</li>"
            )

    dependent = []
    for f in j.fixtures:
        for model in models:
            if f.outcome(model) is Outcome.POLICY_DEPENDENT:
                per_policy = ", ".join(
                    f"{html.escape(policy)} {format_rate(rate)}"
                    for policy, rate in f.policy_rates(model).items()
                )
                dependent.append(
                    f"<code>{html.escape(f.task_id)}</code> ({html.escape(model)}: {per_policy})"
                )
    if dependent:
        these = "This rate changes" if len(dependent) == 1 else "These rates change"
        tail = (
            "it depends on the grader's threshold and is not counted as a model result"
            if len(dependent) == 1
            else "they depend on the grader's threshold and are not counted as model results"
        )
        bullets.append(
            f"<li><b>Policy-dependent.</b> {'; '.join(dependent)}. {these} with the grading "
            f"policy, so {tail}.</li>"
        )
    else:
        bullets.append(
            "<li><b>No policy-dependent results.</b> Every model's rate on every fixture is the "
            f"same under {policies_phrase}.</li>"
        )

    frontier = html.escape(judge_display_name(j.frontier_judge))
    bullets.append(
        f"<li><b>Caveats.</b> Graded blind by {frontier} on {html.escape(j.graded_at)}. "
        f"{j.samples_per_fixture} samples per fixture and no human-kappa calibration, so these "
        "are judge verdicts that have not been checked against human graders. Every saved reply "
        "is graded by the judge alone, with no deterministic screen. Text-channel fixtures only "
        f"({len(j.fixtures)} of them).</li>"
    )
    return bullets


def _judged_panels(j: JudgedData) -> str:
    """Render the judged section's two summary panels.

    Arguments:
        j: The parsed ``judged.json`` artifact.

    Returns:
        The `.grid2` markup: per-model counts of fixtures passed on every
        sample under every policy, and the agreement checks (cross-policy
        divergence, policy-dependent fixtures, and local-judge agreement).
    """
    total = len(j.fixtures)
    model_rows = "\n        ".join(
        f'<tr><td>{html.escape(model)}</td><td class="v">'
        f"{sum(f.outcome(model) is Outcome.PASS for f in j.fixtures)} of {total}</td></tr>"
        for model in j.models
    )
    dependent = [html.escape(f.task_id) for f in j.policy_dependent_fixtures]
    agreement = [
        f'<tr><td>cross-policy divergence</td><td class="v">'
        f"{html.escape(j.cross_policy_divergence)} blind items</td></tr>",
        f'<tr><td>policy-dependent</td><td class="v">'
        f"{', '.join(dependent) if dependent else 'none'}</td></tr>",
    ]
    for model in j.local_judged_models:
        result = local_agreement(j, model)
        if result is None:
            continue
        matching, compared, differing = result
        detail = (
            f" (differs on {', '.join(html.escape(t) for t in differing)})" if differing else ""
        )
        agreement.append(
            f'<tr><td>local + frontier</td><td class="v">{html.escape(model)}: same rate as '
            f"frontier {LOCAL_REFERENCE_POLICY} on {matching} of {compared} fixtures{detail}</td>"
            "</tr>"
        )
    agreement_rows = "\n        ".join(agreement)
    return f"""<div class="grid2">
    <div class="panel teal"><div class="ph">Passed on every sample, every policy</div>
      <table class="mini"><thead><tr><th>Model</th><th>Fixtures</th></tr></thead><tbody>
        {model_rows}
      </tbody></table>
    </div>
    <div class="panel"><div class="ph">Agreement checks</div>
      <table class="mini"><thead><tr><th>Check</th><th>Result</th></tr></thead><tbody>
        {agreement_rows}
      </tbody></table>
    </div>
  </div>"""


def render_judged_section(j: JudgedData) -> str:
    """Render the summary page's judged-fixtures section.

    Every claim in the section is computed from `j`: the fixture and model
    counts, the per-fixture, per-model rates, which dimensions every model
    passes, which models fail which fixtures under every policy, which
    results change with the grading policy, the divergence count, and the
    judge's name and grading date.

    Arguments:
        j: The parsed ``judged.json`` artifact.

    Returns:
        The full inner markup for the `<!-- SLOT:judged_section -->`
        section, from the `<p class="seclabel">` through the closing
        `</ul>`: one fixture-by-model table per judged dimension, two
        summary panels, and the computed findings.
    """
    dimensions = j.dimensions
    frontier = html.escape(judge_display_name(j.frontier_judge))
    labels = join_words([_lower_first(d.label) for d in dimensions])
    policies = join_words([html.escape(p) for p in j.policies])
    graded = "the one model" if len(j.models) == 1 else f"each of {spelled(len(j.models), 'model')}"
    kick = (
        f"{count_of(len(j.fixtures), 'rubric-graded fixture')} in "
        f"{spelled(len(dimensions), 'dimension')} ({html.escape(labels)}), graded blind by a "
        f'neutral <b style="color:var(--violet)">frontier judge</b> ({frontier}, '
        f"{html.escape(j.graded_at)}) under {spelled(len(j.policies), 'grading policy')} "
        f"({policies}). {j.samples_per_fixture} samples per fixture for {graded}."
    )
    local_models = j.local_judged_models
    if local_models:
        kick += (
            f' A reproducible <b style="color:var(--violet)">local judge</b> '
            f"(<code>{html.escape(j.local_judge)}</code>) re-graded "
            f"{html.escape(join_words(local_models))} as a cross-family check; it skips models "
            "from its own family."
        )
    tables = "\n  ".join(_judged_table(d, j.models) for d in dimensions)
    bullets = "\n    ".join(_judged_bullets(j))
    if any(f.outcome(m) is Outcome.POLICY_DEPENDENT for f in j.fixtures for m in j.models):
        rate_note = (
            "One number means the rate held under every policy; several numbers are the "
            f"per-policy rates ({' / '.join(j.policies)})."
        )
    else:
        rate_note = "Every rate held under every policy."
    return f"""<p class="seclabel">Judged fixtures · frontier judge</p>
  <h2>The judged fixtures</h2>
  <p class="kick2">{kick}</p>
  <p class="kick2">Each cell is the share of samples the judge passed. \
{html.escape(rate_note)}</p>
  {tables}
  {_judged_panels(j)}
  <ul class="bul">
    {bullets}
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
    """Render a scorecard's `.vv` verdict label.

    Arguments:
        row: The model's comparison row.

    Returns:
        ``"{summary} · ollama {engine_version}"``, escaped.
    """
    return f"{html.escape(row.verdict.summary)} · ollama {html.escape(row.engine_version)}"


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
    notes = " · with prompt notes" if row.tuned else ""
    sl = (
        "full 9-dimension breakdown · committed baseline · "
        f"TTFT {round(row.ttft_ms)} ms (ref){notes}"
    )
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


def render_scorecards(reports: list[EvalReport], comparison: Comparison) -> str:
    """Render the summary page's per-model `.sc` scorecards.

    Arguments:
        reports: The loaded baseline reports (see ``load_baselines``).
        comparison: The cross-model comparison, used for each report's verdict
            label and TTFT reference figure.

    Returns:
        One `.sc` card per report that carries all nine scorecard dimensions
        and has a matching row (matched by ``model_tag``); a report missing
        either is skipped. The recommended model renders first, then
        ``PHONE_MODEL``, then the rest in the comparison's row order.
        Data-driven: as baselines are committed to ``eval/baselines/v1``, more
        cards render with no code change.
    """
    position = {row.model_tag: i for i, row in enumerate(comparison.rows)}
    eligible: list[tuple[EvalReport, ComparisonRow]] = []
    for report in reports:
        if not _has_full_scorecard(report):
            continue
        if report.model_tag not in position:
            continue
        eligible.append((report, comparison.row(report.model_tag)))

    def sort_key(pair: tuple[EvalReport, ComparisonRow]) -> tuple[int, int]:
        tag = pair[0].model_tag
        if tag == comparison.recommended:
            return (0, 0)
        if tag == PHONE_MODEL:
            return (1, 0)
        return (2, position[tag])

    eligible.sort(key=sort_key)
    return "\n".join(_scorecard(report, row) for report, row in eligible)
