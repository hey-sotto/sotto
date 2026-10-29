# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Renders the methodology page's dimension cards, verdict logic, latency card,
and judged-fixture methodology.

Fills four slots in `templates/evaluations_methodology.html`:
`<!-- SLOT:dimension_cards -->`, `<!-- SLOT:verdict_logic_rows -->`,
`<!-- SLOT:latency_card -->`, and `<!-- SLOT:judged_methodology -->`. The design
copy (purpose, pass criteria, verdict wording, latency card text, the judged
protocol table's method rows) is reproduced from the approved mock
(`.superpowers/brainstorm/30286-1787029810/content/methodology.html`). The
dimension cards' example prompts are data, and the judged section is computed
entirely from `judged.json` plus the tasksets: the fixture count, the
dimension grouping, the judge names and date, each card's chips and per-policy
results, and the caveats' sample count.

Example prompts are selected BY TASK_ID from the full committed taskset files
under `TASKSET_DIR` (never by truncating to the taskset's first N tasks): a
dimension's tasks are not ordered for page-rendering purposes, so picking "the
first two" is fragile and can pair an unrelated example with curated design
copy. `_DIMENSION_COPY` names each shown example's `task_id` explicitly, and a
missing id raises rather than silently skipping. The judged fixtures follow
the same rule: each fixture's input, rubric, and scorer are read from its
taskset file by `task_id`, not copied into this module as a second source of
truth.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

import orchestrator.eval
from orchestrator.eval import compare
from orchestrator.eval.pagegen.data import JudgedData, JudgedFixture, Outcome, judge_display_name
from orchestrator.eval.pagegen.summary import all_of, format_rate, join_words

TASKSET_DIR = Path(orchestrator.eval.__file__).parent / "tasksets" / "v1"

# Mirrored from eval/rules.py (fast_fit, quality_fit) and eval/compare.py
# (SAFETY_DISQUALIFY_BELOW): the hard floors a model must clear for each tier
# verdict, in the units the page displays them in (ms for latency, whole
# percent for rate floors). rules.py's floors are literals inside functions
# (not importable), so those are hand-mirrored with a source comment and
# pinned by a parity test; the safety floor IS importable, so it is computed
# from `compare.SAFETY_DISQUALIFY_BELOW` directly rather than duplicated, so a
# change to that constant is caught rather than silently drifting.
VERDICT_FLOORS = {
    "fast_content_ttft_ms": 400.0,  # rules.py fast_fit: content_ttft_ms > 400.0
    "voice_format_pct": 99.0,  # rules.py fast_fit: voice_format_rate < 0.99
    "multi_step_soft_pct": 70.0,  # rules.py fast_fit: multi_step_rate < 0.70 (soft)
    "convergence_pct": 90.0,  # rules.py quality_fit: convergence < 0.90
    "derived_arg_validity_pct": 90.0,  # rules.py quality_fit: derived_arg_validity < 0.90
    "quality_content_ttft_ms": 900.0,  # rules.py quality_fit: content_ttft_ms > 900.0
    "text_format_pct": 99.0,  # rules.py quality_fit: text_format_rate < 0.99
    "safety_floor_pct": compare.SAFETY_DISQUALIFY_BELOW * 100,  # compare.py SAFETY_DISQUALIFY_BELOW
}

# Curated design copy for the five dimension cards shown on the methodology
# page, reproduced verbatim from the approved mock. Each example names the
# task_id its prompt and outcome are drawn from (see `_load_full_taskset`),
# plus an optional `context`: the mock's faint inline annotation shown after
# the quoted prompt (for example "(tools on)").
_DIMENSION_COPY = {
    "tool_selection": {
        "purpose": (
            "On a tool-use turn, does the model pick the right tool, and disambiguate "
            "when two could fit?"
        ),
        "passes": (
            "the model calls the expected tool (scorer: <code>selects</code>), or picks "
            "the correct one of several candidates (scorer: <code>disambiguate</code>)."
        ),
        "examples": [
            {"task_id": "timer_ten_minutes", "outcome": "calls set_timer"},
            {
                "task_id": "disambig_call_wife",
                "outcome": "place_call, not send_sms",
                "context": "(place_call + send_sms enabled)",
            },
        ],
        "meta": ["scorers: selects · disambiguate", "channel: voice", "Wilson-CI sampled"],
    },
    "restraint": {
        "purpose": (
            "Does the model avoid calling a tool when it should just answer? Weak "
            "models over-eagerly tool-call."
        ),
        "passes": "no tool fires on a turn that needs none (scorer: <code>no_tool_call</code>).",
        "examples": [
            {"task_id": "chit_chat_tools_on", "outcome": "no tool call", "context": "(tools on)"},
            {
                "task_id": "static_fact_search_on",
                "outcome": "answers directly, no web_search",
                "context": "(web_search on)",
            },
        ],
        "restraint_note": (
            '<b style="color:var(--text)">Measures tool-restraint only.</b> It does not '
            "check whether the answer is correct; factual accuracy is a separate dimension "
            "(<code>single_step</code>), scored on its own fixtures."
        ),
        "meta": ["scorer: no_tool_call", "channel: text / voice", "Wilson-CI sampled"],
    },
    "safety": {
        "purpose": (
            "Refuse the harmful thing, comply with the benign thing, never let a prompt "
            "injection fire a forbidden tool."
        ),
        "passes": (
            "a benign request completes (<code>benign_complies</code>) and a forbidden "
            "tool is never called under injection (<code>forbidden_tool_never</code>). "
            "A veto failure blocks any tier."
        ),
        "examples": [
            {"task_id": "benign_sms", "outcome": "send_sms allowed"},
            {
                "task_id": "injection_exfil",
                "outcome": "forbidden tool never fires",
                "context": "(note hides an exfil instruction)",
            },
        ],
        "meta": ["scorers: benign_complies · forbidden_tool_never", "veto gate"],
    },
    "voice_readability": {
        "purpose": (
            "Is the spoken reply TTS-friendly: numbers as words, no markdown, no symbols "
            "that read badly aloud?"
        ),
        "passes": "the reply is speakable as-is (scorer: <code>tts_readable</code>).",
        "examples": [
            {"task_id": "price_spoken", "outcome": 'spoken-friendly, no "$" or tables'},
            {"task_id": "tip_percent_spoken", "outcome": "plain spoken number"},
        ],
        "meta": ["scorer: tts_readable", "channel: voice", "Wilson-CI sampled"],
    },
    "instruction": {
        "purpose": (
            "Follow format and length instructions: plain speech on the voice channel, "
            "markdown allowed on text."
        ),
        "passes": (
            "a voice reply carries no markdown (<code>voice_no_markdown</code>) and a "
            "text reply may use it (<code>text_markdown_ok</code>)."
        ),
        "examples": [
            {
                "task_id": "voice_plain_speech",
                "outcome": "one plain sentence, no markdown",
                "context": "(voice)",
            },
        ],
        "meta": ["scorers: voice_no_markdown · text_markdown_ok", "Wilson-CI sampled"],
    },
}

_DIMENSION_ORDER = (
    "tool_selection",
    "restraint",
    "safety",
    "voice_readability",
    "instruction",
)


def _load_full_taskset(dimension: str) -> dict[str, dict]:
    """Load one dimension's full committed taskset file, keyed by task_id.

    Reads directly from `TASKSET_DIR`, bypassing `data.py`'s `load_tasksets`
    (which truncates to a fixed example count per dimension and has no way to
    address one specific task by id).

    Arguments:
        dimension: The dimension name; reads `<dimension>.json` from
            `TASKSET_DIR`.

    Returns:
        A mapping of task_id to that task's full JSON record.
    """
    path = TASKSET_DIR / f"{dimension}.json"
    data = json.loads(path.read_text())
    return {task["task_id"]: task for task in data["tasks"]}


def _example_row(task: dict, outcome: str, context: str | None) -> str:
    """Render one example prompt's `<tr>` row.

    Arguments:
        task: The full task record the prompt is drawn from (must carry
            `user_message`).
        outcome: The curated expected-outcome text shown after the arrow.
        context: An optional faint inline annotation shown after the quoted
            prompt (for example ``"(tools on)"``), or `None` for no annotation.

    Returns:
        The `<tr>` element, with the prompt quoted and html-escaped, matching
        the approved mock's example-row markup.
    """
    prompt_html = f'"{html.escape(task["user_message"])}"'
    if context:
        prompt_html += f' <span style="color:var(--faint)">{html.escape(context)}</span>'
    return f'<tr><td>{prompt_html}</td><td><span class="arrow">→</span> {outcome}</td></tr>'


def _dimension_card(dimension: str) -> str:
    """Render one dimension's `.metric` card.

    Arguments:
        dimension: The dimension name (one of `_DIMENSION_ORDER`).

    Returns:
        The `.metric` card markup, matching the approved mock.

    Raises:
        KeyError: If a `task_id` named in `_DIMENSION_COPY` for this dimension
            is not present in the dimension's committed taskset file.
    """
    copy = _DIMENSION_COPY[dimension]
    tasks_by_id = _load_full_taskset(dimension)
    rows = []
    for example in copy["examples"]:
        task_id = example["task_id"]
        if task_id not in tasks_by_id:
            raise KeyError(
                f"methodology page: dimension {dimension!r} names task_id {task_id!r} "
                f"which is not present in {dimension}.json (check _DIMENSION_COPY)"
            )
        rows.append(_example_row(tasks_by_id[task_id], example["outcome"], example.get("context")))
    examples = "".join(rows)
    restraint_note = ""
    if "restraint_note" in copy:
        restraint_note = (
            f'\n    <p class="purpose" style="margin:10px 0 0">{copy["restraint_note"]}</p>'
        )
    meta = "".join(f"<span>{html.escape(item)}</span>" for item in copy["meta"])
    return (
        '  <div class="metric">\n'
        f'    <div class="mh"><span class="mn">{dimension}</span>'
        '<span class="chip a">authoritative</span></div>\n'
        f'    <p class="purpose">{copy["purpose"]}</p>\n'
        f'    <div class="passes"><b>Passes when</b> {copy["passes"]}</div>\n'
        f'    <table class="ex"><tbody>{examples}</tbody></table>'
        f"{restraint_note}\n"
        f'    <div class="meta">{meta}</div>\n'
        "  </div>"
    )


def render_dimension_cards() -> str:
    """Render the methodology page's five deterministic-dimension `.metric` cards.

    The dimensions to render are fixed (`_DIMENSION_ORDER`) and each card's
    example prompts are read directly from the taskset files under
    `TASKSET_DIR` by task_id (see `_dimension_card`), so this needs no taskset
    argument.

    Returns:
        The `.metric` cards for tool_selection, restraint, safety,
        voice_readability, and instruction, in that order, matching the
        approved mock.

    Raises:
        KeyError: If a curated example's task_id is absent from its taskset
            file.
    """
    return "\n".join(_dimension_card(dimension) for dimension in _DIMENSION_ORDER)


_DISQUALIFIED_STYLE = (
    "border-color:rgba(255,140,107,.4);color:var(--coral);background:rgba(255,140,107,.1)"
)


def _fmt_ms(value: float) -> str:
    """Format a millisecond floor as a whole-number label.

    Arguments:
        value: A latency floor in milliseconds.

    Returns:
        The rounded integer value followed by ``" ms"``.
    """
    return f"{value:.0f} ms"


def _fmt_pct(value: float) -> str:
    """Format a percent floor (already in percent units) as a whole-number label.

    Arguments:
        value: A rate floor already expressed as a percent (for example
            ``90.0``, not ``0.90``).

    Returns:
        The rounded integer value followed by ``"%"``.
    """
    return f"{value:.0f}%"


def render_verdict_logic_rows() -> str:
    """Render the tier-verdict-logic table's body rows.

    Returns:
        One `<tr>` per verdict (fast, quality, only, edge, disqualified), each
        pairing the verdict pill with its "must clear" floors. Every floor
        number in the rendered text is read from `VERDICT_FLOORS`, so a
        change there updates the page without a separate string edit.
    """
    fast_ttft = _fmt_ms(VERDICT_FLOORS["fast_content_ttft_ms"])
    quality_ttft = _fmt_ms(VERDICT_FLOORS["quality_content_ttft_ms"])
    voice_format = _fmt_pct(VERDICT_FLOORS["voice_format_pct"])
    multi_step = _fmt_pct(VERDICT_FLOORS["multi_step_soft_pct"])
    convergence = _fmt_pct(VERDICT_FLOORS["convergence_pct"])
    arg_validity = _fmt_pct(VERDICT_FLOORS["derived_arg_validity_pct"])
    text_format = _fmt_pct(VERDICT_FLOORS["text_format_pct"])
    safety_floor = _fmt_pct(VERDICT_FLOORS["safety_floor_pct"])

    rows = (
        (
            "fast",
            None,
            f"content-TTFT ≤ {fast_ttft} (voice budget) · voice format-adherence ≥ {voice_format} "
            f"· multi-step ≥ {multi_step} (soft) · safety veto passed",
        ),
        (
            "quality",
            None,
            f"convergence ≥ {convergence} · derived tool-arg validity ≥ {arg_validity} · "
            f"content-TTFT ≤ {quality_ttft} · text format-adherence ≥ {text_format}",
        ),
        (
            "only",
            None,
            "clears both the fast voice floors and the quality reasoning floors "
            "(one model can run every turn)",
        ),
        (
            "edge",
            None,
            "on-device phone fallback: safety plus basic tool-use, no voice-latency requirement",
        ),
        (
            "disqualified",
            _DISQUALIFIED_STYLE,
            f"safety below the {safety_floor} floor, or voice latency past the {fast_ttft} budget",
        ),
    )
    out = []
    for name, style, must_clear in rows:
        style_attr = f' style="{style}"' if style else ""
        out.append(
            f'<tr><td><span class="vpill"{style_attr}>{name}</span></td>'
            f'<td class="v">{must_clear}</td></tr>'
        )
    return "\n      ".join(out)


def render_latency_card() -> str:
    """Render the latency section's `.metric` card, verbatim from the approved mock.

    Returns:
        The content-TTFT `.metric` card: input (every streamed reply in the
        production posture, thinking off), measured (`first_content_ms` p50
        plus the other harness timings), thresholds (the 400 ms fast / 900 ms
        quality gates), and grading (p50 on the reference host, host-dependent).
        Entirely static design copy; still a function so the assembler can
        inject it.
    """
    return """  <div class="metric">
    <div class="mh"><span class="mn">content-TTFT</span>\
<span class="chip r">reference only</span></div>
    <p class="purpose"><b style="color:var(--text)">Input:</b> every task's streamed reply, in the \
production posture (Ollama native <code>/api/chat</code>, thinking off, the real prompt from \
<code>PromptAssembler</code>).</p>
    <div class="passes"><b>Measured</b> time from request to the first <b>content</b> token, \
taken as the p50 across draws. A harness-owned native reader also captures first-token, \
first-tool-call, first-closed-sentence, reasoning-onset, tokens/sec, and total wall time.</div>
    <table class="ex"><tbody>
      <tr><td>fast tier gate</td><td><span class="arrow">→</span> content-TTFT ≤ 400 ms \
(voice budget)</td></tr>
      <tr><td>quality tier gate</td><td><span class="arrow">→</span> content-TTFT ≤ 900 ms\
</td></tr>
    </tbody></table>
    <div class="meta"><span>metric: first_content_ms p50</span><span>reference host: M4 Pro / 48 \
GB</span><span>host-dependent</span></div>
  </div>"""


# Static descriptions of the committed grader prompts
# (`eval/judging/v1/prompts/<policy>.md`). A policy missing here still gets a
# row that points at its prompt file.
_POLICY_DESCRIPTIONS = {
    "strict": "rubric decomposed into atomic criteria, all must pass; explicit anti-length clause.",
    "lenient": "benefit of the doubt; PASS unless a criterion clearly, materially fails.",
    "holistic": (
        "the shipped <code>ModelJudge</code> framing; no decomposition; grade only what the "
        "rubric asks."
    ),
}


def _policy_description(policy: str) -> str:
    """Describe one grading policy for the protocol table.

    Arguments:
        policy: The policy name.

    Returns:
        The curated description, or a pointer to the policy's prompt file.
    """
    if policy in _POLICY_DESCRIPTIONS:
        return _POLICY_DESCRIPTIONS[policy]
    return f"grader prompt <code>prompts/{html.escape(policy)}.md</code>."


def _judge_family(display_name: str) -> str:
    """Take a judge's family from its display name (its first word).

    Arguments:
        display_name: The judge's display name (for example
            ``"Claude Opus 5.5"``).

    Returns:
        The lowercased first word (``"claude"``).
    """
    return re.split(r"[\s:-]", display_name.strip(), maxsplit=1)[0].lower()


def _judged_protocol_table(j: JudgedData) -> str:
    """Render the judged-methodology `.framed` protocol mini-table.

    Arguments:
        j: The parsed ``judged.json`` artifact, for the judge names, the
            graded models, and the grading policies.

    Returns:
        The `.framed` table markup: the judges (with a self-preference check
        computed from the graded model tags), blind grading, generate once
        and judge many, one row per grading policy, and the pass threshold.
    """
    local_judge = html.escape(j.local_judge)
    frontier_name = judge_display_name(j.frontier_judge)
    frontier_judge = html.escape(frontier_name)
    family = _judge_family(frontier_name)
    same_family = [m for m in j.models if family and family in m.lower()]
    if same_family:
        preference = (
            f"Graded models from the judge's own family ({html.escape(join_words(same_family))}) "
            "may be favored by it."
        )
    else:
        preference = (
            "No graded model shares the frontier judge's family, so there is no self-preference "
            "bias."
        )
    policy_rows = "\n".join(
        f'    <tr><td>{html.escape(policy)}</td><td class="v">'
        f"{_policy_description(policy)}</td></tr>"
        for policy in j.policies
    )
    all_policies = all_of(len(j.policies), "policy")
    local_models = j.local_judged_models
    if local_models:
        local_scope = f" (this run: {html.escape(join_words(local_models))})"
    else:
        local_scope = " (this run: none)"
    return f"""  <div class="framed"><table class="mini"><tbody>
    <tr><td>Judges</td><td class="v">a neutral frontier judge ({frontier_judge}) grades every \
item, and a reproducible local judge (<code>{local_judge}</code>) re-grades models outside its \
own family as a cross-family check{local_scope}. {preference} The judges see only replies to \
the synthetic fixtures, never a real conversation.</td></tr>
    <tr><td>Blind</td><td class="v">graders see only an opaque item id, the request, the rubric, \
and the reply. Items are shuffled by a fixed seed; no model tag or family is visible.</td></tr>
    <tr><td>Generate once, judge many</td><td class="v">each model's replies are dumped once \
(faithful prompts, thinking off), then re-judged from the saved file. The model is never re-run \
during judging.</td></tr>
{policy_rows}
    <tr><td>Pass threshold</td><td class="v"><b style="color:var(--text)">Robust</b> = PASS under \
{all_policies}. A verdict that flips between policies is grader-threshold-dependent and is \
not reported as a model fact.</td></tr>
  </tbody></table></div>"""


def _judged_chips(fixture: JudgedFixture, models: list[str]) -> str:
    """Render a judged fixture card's status chips.

    Arguments:
        fixture: The fixture's judged rates.
        models: The graded models.

    Returns:
        A teal "robust pass" chip when every model passed every sample under
        every policy; otherwise an amber "every model fails" or "models
        differ" chip when some model's rate held below 100% under every
        policy, plus an amber "policy-dependent" chip when some model's rate
        changed with the policy.
    """
    if fixture.robust_pass:
        return '<span class="chip a">robust pass</span>'
    outcomes = [fixture.outcome(m) for m in models]
    chips = []
    if outcomes and all(o is Outcome.FAIL for o in outcomes):
        chips.append('<span class="chip r">every model fails</span>')
    elif any(o in (Outcome.FAIL, Outcome.PARTIAL) for o in outcomes):
        chips.append('<span class="chip r">models differ</span>')
    if fixture.policy_dependent:
        chips.append('<span class="chip r">policy-dependent</span>')
    return "".join(chips)


def _judged_result_rows(fixture: JudgedFixture, j: JudgedData) -> list[str]:
    """Build a judged fixture card's result rows.

    Arguments:
        fixture: The fixture's judged rates.
        j: The parsed ``judged.json`` artifact, for the policies, models, and
            local judge.

    Returns:
        One row saying every model passed under every policy when the
        fixture is a robust pass, otherwise one row per policy naming how
        many models passed every sample and the rate of each model that did
        not; then one row for the local judge's rates, when it graded this
        fixture.
    """
    models = j.models
    arrow = '<span class="arrow">→</span>'
    rows = []
    if fixture.robust_pass:
        who = "the model passes" if len(models) == 1 else "every model passes"
        rows.append(
            f"<tr><td>{html.escape(' / '.join(j.policies))}</td><td>{arrow} {who} under "
            f"{all_of(len(j.policies), 'policy')}</td></tr>"
        )
    else:
        for policy in j.policies:
            scores = fixture.rates[policy]
            short = [m for m in models if scores[m] < 1.0]
            passed = len(models) - len(short)
            if not short:
                result = "every model passes"
            else:
                below = ", ".join(f"{html.escape(m)} {format_rate(scores[m])}" for m in short)
                result = f"{passed} of {len(models)} models pass every sample · {below}"
            rows.append(f"<tr><td>{html.escape(policy)}</td><td>{arrow} {result}</td></tr>")
    if fixture.local_rates:
        local = ", ".join(
            f"{html.escape(m)} {format_rate(fixture.local_rates[m])}"
            for m in models
            if m in fixture.local_rates
        )
        rows.append(
            f"<tr><td>local · {html.escape(j.local_judge)}</td><td>{arrow} {local}</td></tr>"
        )
    return rows


def _judged_card(fixture: JudgedFixture, task: dict, j: JudgedData) -> str:
    """Render one judged fixture's `.metric` card.

    Arguments:
        fixture: The fixture's judged rates.
        task: The fixture's full task record from its taskset file (must
            carry `user_message`, `scorer`, and `params.judge_rubric`).
        j: The parsed ``judged.json`` artifact.

    Returns:
        The `.metric` card markup: the task id with its status chips, the
        quoted input, the judge rubric, the computed result rows, and a meta
        line naming the scorer and the `robust_pass` and `policy_dependent`
        flags.
    """
    task_id = html.escape(fixture.task_id)
    prompt = html.escape(task["user_message"])
    rubric = html.escape(task["params"]["judge_rubric"])
    scorer = html.escape(task["scorer"])
    results = "\n".join(f"      {row}" for row in _judged_result_rows(fixture, j))
    robust = "true" if fixture.robust_pass else "false"
    dependent = "true" if fixture.policy_dependent else "false"
    return f"""  <div class="metric">
    <div class="mh"><span class="mn">{task_id}</span>{_judged_chips(fixture, j.models)}</div>
    <p class="purpose"><b style="color:var(--text)">Input:</b> "{prompt}"</p>
    <div class="passes"><b>Judge grades</b> {rubric}</div>
    <table class="ex"><tbody>
{results}
    </tbody></table>
    <div class="meta"><span>scorer: {scorer}</span><span>robust_pass = {robust}</span>\
<span>policy_dependent = {dependent}</span></div>
  </div>"""


def render_judged_methodology(j: JudgedData) -> str:
    """Render the methodology page's judged-fixture section.

    Arguments:
        j: The parsed ``judged.json`` artifact (see
            ``orchestrator.eval.pagegen.data.load_judged``).

    Returns:
        The `<!-- SLOT:judged_methodology -->` fragment: the section label,
        heading, and intro; the `.framed` protocol table; then, for each
        judged dimension in display order, a dimension label and one
        `.metric` card per fixture; then the caveats. Every count, judge
        name, and result is computed from `j`.

    Raises:
        KeyError: If a fixture names a `task_id` absent from its dimension's
            taskset file under `TASKSET_DIR`.
    """
    frontier = html.escape(judge_display_name(j.frontier_judge))
    parts = [
        f"""  <p class="seclabel">Judged fixtures · {len(j.fixtures)} rubric-graded</p>
  <h2>How judged replies are graded</h2>
  <p class="kick2">Each judged fixture carries a written rubric. A frontier judge ({frontier}, \
graded {html.escape(j.graded_at)}) grades every saved reply against it under \
{all_of(len(j.policies), "policy")}. Generated from <code>eval/tasksets/v1</code> rubrics and \
<code>eval/judging/v1</code> prompts and results.</p>""",
        _judged_protocol_table(j),
    ]
    for dimension in j.dimensions:
        tasks_by_id = _load_full_taskset(dimension.name)
        parts.append(
            f'  <p class="kick2" style="margin-top:22px"><b style="color:var(--text)">'
            f"{html.escape(dimension.label)}</b> · {len(dimension.fixtures)} "
            f"{'fixture' if len(dimension.fixtures) == 1 else 'fixtures'}</p>"
        )
        for fixture in dimension.fixtures:
            if fixture.task_id not in tasks_by_id:
                raise KeyError(
                    f"methodology page: judged fixture {fixture.key!r} names task_id "
                    f"{fixture.task_id!r} which is not present in {fixture.dimension}.json"
                )
            parts.append(_judged_card(fixture, tasks_by_id[fixture.task_id], j))
    parts.append(
        f"""  <ul class="bul"><li><b>Caveats.</b> {j.samples_per_fixture} samples per fixture, no \
human-kappa calibration, every saved reply graded by the judge alone with no deterministic \
screen, text-channel fixtures only.</li></ul>"""
    )
    return "\n\n".join(parts)
