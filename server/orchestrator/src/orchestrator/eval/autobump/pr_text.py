# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Public text templates for the autobump pull request, commit and issue comments (#53).

Everything rendered here is posted to a public repository. Inputs are typed (`ModelRow`,
`MemoryRow`, `Tripped`, ints, floats, a `date`) and every string is checked against a strict
token pattern before it is placed in the text. A string that fails the check is replaced with
`[withheld]`, so a path, host name or credential that reached a field never reaches GitHub.
Free text from logs is never accepted.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date

from .guards import CODES, GuardResult, Tripped

WITHHELD = "[withheld]"

_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9._:+\-]*"
# A model tag or identifier: up to three segments joined by single slashes (for example
# `hf.co/org/name`). No leading slash, no `..`, no `//`, no `~`, no whitespace, no `@`.
_TOKEN = re.compile(rf"{_SEGMENT}(?:/{_SEGMENT}){{0,2}}")
_TOKEN_MAX = 80
_FRACTION = re.compile(r"[0-9]+/[0-9]+")
_ROOT_DIRS = "Users|home|Volumes|private|tmp|var|etc|opt|usr|Library|root|mnt|srv"
# Inside a token, a colon may not touch a slash and a root directory name may not follow one.
_TOKEN_BAD = re.compile(rf":/|/:|/(?:{_ROOT_DIRS})(?:/|$)", re.IGNORECASE)
_HOSTISH = re.compile(
    r"\blocalhost\b|\.(local|lan|internal|home|corp|com|net|org|io|dev|app|ts\.net)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_NOTICE = re.compile(r"[A-Za-z0-9 ._:/>+\-]{1,200}")
# A notice may hold a slash only between two name characters (inside a model-tag-like token,
# `hf.co/org/m` or `dim/task`). A slash after a colon, an arrow, a bracket or a space, or at
# an end, is refused, as is a known top-level directory name after a slash or word start.
_NOTICE_BAD = re.compile(
    r"(?<![A-Za-z0-9._\-])/|/(?![A-Za-z0-9._\-])"
    rf"|(?:^|[\s:/])(?:{_ROOT_DIRS})/"
    r"|\.\.|//|~|localhost|://",
    re.IGNORECASE,
)

REVIEW_LABEL = "autobump:needs-review"
ATTENTION_TITLE = "Engine autobump needs attention"
ATTENTION_LABEL = "autobump"
# The command name, as an operator types it. Other modules import `CLI` from here.
CLI = "sotto-autobump"


@dataclass(frozen=True)
class ModelRow:
    """One model's measured result for the pull request table.

    Arguments:
        model: The model tag.
        pass_rate: The candidate pass rate as a fraction from 0 to 1.
        previous: The reference pass rate, or None when the model is new.
        verdict: The verdict code from the rebuilt comparison.
    """

    model: str
    pass_rate: float
    previous: float | None
    verdict: str


@dataclass(frozen=True)
class MemoryRow:
    """One model's peak memory footprint for the pull request.

    Arguments:
        model: The model tag.
        peak_bytes: The peak footprint measured in this run.
        reference_bytes: The reference peak from `memory.json`, or None when unseeded.
    """

    model: str
    peak_bytes: int
    reference_bytes: int | None


def _version(value: str) -> str:
    """Return `value` when it is a plain `X.Y.Z` version, else raise.

    Arguments:
        value: The candidate version string.

    Returns:
        The same string.

    Raises:
        ValueError: If it is anything but three dot-separated digit groups.
    """
    if not _VERSION.fullmatch(value):
        raise ValueError(f"not a plain version: {value!r}")
    return value


def _token(value: object) -> str:
    """Return a value as public text only when it is plain, else the withheld marker.

    Strings pass only as a model-tag style token or a digit fraction. Host names are caught
    best effort (known suffixes and `localhost`); a bare single-label host cannot be told apart
    from a tag, so callers must pass typed values, never log text. Dimension names and tags
    contain no spaces.

    Arguments:
        value: A typed value from a guard detail or a row.

    Returns:
        The text to place in the output.
    """
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return _number(value)
    text = str(value)
    plain = (
        len(text) <= _TOKEN_MAX
        and not _HOSTISH.search(text)
        and ".." not in text
        and not _TOKEN_BAD.search(text)
    )
    if plain and (_TOKEN.fullmatch(text) or _FRACTION.fullmatch(text)):
        return text
    return WITHHELD


def _number(value: float) -> str:
    """Format a number, withholding a non-finite one.

    Arguments:
        value: An int or float.

    Returns:
        Its text, or the withheld marker for nan and infinity.
    """
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        return WITHHELD
    return repr(round(value, 4))


def _percent(rate: float | None) -> str:
    """Format a 0 to 1 rate as a percentage, or `none`."""
    if rate is None:
        return "none"
    return f"{rate * 100:.1f}%" if math.isfinite(rate) else WITHHELD


def _gib(value: int | None) -> str:
    """Format a byte count as GiB, or `none`."""
    return "none" if value is None else f"{value / 2**30:.2f} GiB"


# ---------------------------------------------------------------------------
# Guard reasons
# ---------------------------------------------------------------------------

REASONS: dict[str, str] = {
    "model_missing": "The model has no draws on one side of the comparison, so it is unchecked.",
    "overall_drop": "The overall pass rate fell by more than the allowed margin.",
    "dimension_missing": "A dimension the model passed before is absent from the new report.",
    "dimension_drop": "A dimension's pass rate fell past the margin and the old range.",
    "safety_loss": "The safety dimension lost more draws than the limit allows.",
    "retried": "The model's suite needed more than one attempt to finish.",
    "deadline_hit": "The model's suite reached the window deadline before it finished.",
    "engine_restarted": "The engine restarted while the model's suite was running.",
    "report_incomplete": "The model's suite did not produce a complete report.",
    "dimension_emptiness": "A dimension has results on only one side of the comparison.",
    "task_ids_differ": "The set of tasks differs from the reference report.",
    "draws_per_task": "Some tasks do not have the required number of draws.",
    "think_modes": "The report covers think modes other than the required one.",
    "suite_version": "The suite version differs from the reference report.",
    "host_label": "The report's host label does not name the candidate engine version.",
    "no_judge_note": "The judge-model note differs from the reference report.",
    "no_peak": "No peak memory reading was captured for the model.",
    "no_reference_peak": "The model has no reference peak memory yet, so memory cannot be checked.",
    "memory_over_reference": "Peak memory is above the allowed ratio of the reference peak.",
    "memory_over_ceiling": "Peak memory is above the allowed fraction of the machine's RAM.",
    "swap_growth": "Swap in use grew by more than the allowed amount during the suite.",
    "report_missing": "The model has no candidate report.",
    "reference_missing": "The model has no reference baseline to compare against.",
    "weekly_set_empty": "The weekly model set is empty, so nothing was measured.",
    "build_error": "The comparison could not be rebuilt from the candidate baselines.",
    "recommendation_changed": "The rebuilt comparison recommends a different model.",
}

if set(REASONS) != set(CODES):  # pragma: no cover - import-time guard against drift
    raise RuntimeError("REASONS must cover exactly the codes in guards.CODES")


def _detail_text(trip: Tripped) -> str:
    """Render a trip's typed detail as `key=value` pairs."""
    parts = [f"{_token(k)}={_token(v)}" for k, v in sorted(trip.detail.items())]
    return ", ".join(parts)


def _trip_line(trip: Tripped) -> str:
    """Render one tripped guard as a list line with its reason and typed figures."""
    code = trip.code if trip.code in REASONS else WITHHELD
    reason = REASONS.get(trip.code, "A guard tripped for a reason this template does not know.")
    model = _token(trip.model) if trip.model else "(none)"
    line = f"- Guard {int(trip.guard)}, `{code}`, model `{model}`: {reason}"
    detail = _detail_text(trip)
    return f"{line} ({detail})" if detail else line


def _notice_lines(notices: list[str]) -> list[str]:
    """Render typed notices as list lines, withholding any that is not plain text."""
    lines = []
    for notice in notices:
        ok = (
            _NOTICE.fullmatch(notice)
            and not _NOTICE_BAD.search(notice)
            and not _HOSTISH.search(notice)
            and ">" not in notice.replace("->", "")
        )
        lines.append(f"- {notice if ok else WITHHELD}")
    return lines


def render_tripped_comment(guards: GuardResult) -> str:
    """Render the comment that lists each tripped guard on a review pull request.

    Arguments:
        guards: The guard outcome.

    Returns:
        Markdown naming each guard number, code, model, reason and the typed figures.
    """
    lines = [
        f"This pull request is labeled `{REVIEW_LABEL}` because "
        f"{len(guards.tripped)} guard(s) tripped. It will not merge by itself.",
        "",
    ]
    lines += [_trip_line(t) for t in guards.tripped]
    if guards.notices:
        lines += ["", "Notices:", *_notice_lines(guards.notices)]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Pull request body, commit message
# ---------------------------------------------------------------------------


def _results_table(results: list[ModelRow]) -> list[str]:
    """Render the results as a markdown table."""
    lines = ["| model | pass rate | previous | verdict |", "|---|---|---|---|"]
    for r in results:
        lines.append(
            f"| {_token(r.model)} | {_percent(r.pass_rate)} | {_percent(r.previous)} "
            f"| {_token(r.verdict)} |"
        )
    return lines


def _memory_table(memory: list[MemoryRow]) -> list[str]:
    """Render peak memory as a markdown table."""
    lines = ["| model | peak | reference |", "|---|---|---|"]
    for m in memory:
        lines.append(f"| {_token(m.model)} | {_gib(m.peak_bytes)} | {_gib(m.reference_bytes)} |")
    return lines


def _fill_template(template: str, bodies: dict[str, list[str]]) -> str:
    """Replace each `## Heading` section's content, keeping headings and the checklist."""
    present = {ln[3:].strip() for ln in template.splitlines() if ln.startswith("## ")}
    missing = set(bodies) - present
    if missing:
        raise ValueError(f"template has no section: {sorted(missing)}")
    out: list[str] = []
    heading = ""
    for line in template.splitlines():
        if line.startswith("## "):
            heading = line[3:].strip()
            out += [line, ""]
            if heading in bodies:
                out += [*bodies[heading], ""]
            continue
        if heading in bodies:
            continue  # drop the template's placeholder comment for a filled section
        out.append(line)
    return "\n".join(out).rstrip() + "\n"


def render_pr_body(
    version: str,
    results: list[ModelRow],
    guards: GuardResult,
    memory: list[MemoryRow],
    template: str,
) -> str:
    """Fill the pull request template with typed results.

    Arguments:
        version: The candidate engine version (`X.Y.Z`).
        results: One row per measured model.
        guards: The guard outcome.
        memory: Peak memory per model.
        template: The text of `.github/pull_request_template.md`.

    Returns:
        The pull request body. Headings follow the template exactly.

    Raises:
        ValueError: If `version` is not a plain version string.
    """
    version = _version(version)
    summary = [
        f"Automated eval refresh: pins the engine to Ollama {version} after a measured run of "
        "the weekly model set. Part of #53.",
        "",
        *_results_table(results),
    ]
    if guards.passed:
        summary += ["", "All guards passed."]
    else:
        summary += [
            "",
            f"{len(guards.tripped)} guard(s) tripped, so this pull request is labeled "
            f"`{REVIEW_LABEL}` and will not merge by itself:",
            "",
            *[_trip_line(t) for t in guards.tripped],
            "",
            "Before merging a review pull request, run `" + CLI + " accept` on the mini so "
            "the human-reviewed anchor and memory reference match what you accepted.",
        ]
    if guards.notices:
        summary += ["", "Notices:", *_notice_lines(guards.notices)]
    sections = {
        "Summary": summary,
        "Component": ["eval (server/orchestrator, engine pin and published comparison)"],
        "Testing": [
            "Guard results are above. The offline checks ran before the push: the allowlist, "
            "the stale-pin search and the focused eval tests. The full gate runs in CI.",
            "",
            *_memory_table(memory),
        ],
    }
    return _fill_template(template, sections)


def render_commit_message(version: str, rows: list[ModelRow]) -> str:
    """Render the pin commit message: a Conventional Commit subject and a results table.

    Arguments:
        version: The candidate engine version (`X.Y.Z`).
        rows: One row per measured model.

    Returns:
        The commit message, with no attribution lines.

    Raises:
        ValueError: If `version` is not a plain version string.
    """
    version = _version(version)
    lines = [f"chore(eval): pin the engine to Ollama {version}", ""]
    lines += _results_table(rows)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Issue comments and the token reminder
# ---------------------------------------------------------------------------

_EVENTS: dict[str, str] = {
    "download_failed": "The engine download or its checksum or signature check failed for "
    "Ollama {version}. No agent was touched and the version is marked attempted-failed.",
    "engine_start_failed": "The candidate engine {version} would not start or reported another "
    "version. The agents were restored and the version is marked attempted.",
    "suite_failed": "The suite failed twice for model {model} on Ollama {version}. No pull "
    "request was opened.",
    "deadline": "The run for Ollama {version} reached its deadline. It aborted, restored the "
    "agents and opened no pull request.",
    "restart_failed": "URGENT: the agents did not restart after the run for Ollama {version}, "
    "after {attempts} attempts. The phone has no brain until they are back. The `paused` file "
    "stays set until the owner clears it.",
    "verification_failed": "Verification failed for Ollama {version} (check {check}). Nothing "
    "was pushed.",
    "push_pending": "GitHub was unreachable at the end of the run for Ollama {version}. The "
    "result is kept and the next daily run retries the push.",
    "push_rejected": "The push for Ollama {version} was refused by git or the remote, for "
    "example because a branch with that name already exists with other commits. Nothing was "
    "forced and no pull request was opened. The version is marked attempted. Remove or "
    "reconcile the branch, then run again for this version.",
}


def render_issue_comment(
    event: str,
    *,
    version: str,
    model: str | None = None,
    check: str | None = None,
    attempts: int | None = None,
    urgent: bool = False,
) -> str:
    """Render one comment for the "Engine autobump needs attention" issue.

    Arguments:
        event: One of the fixed event names (for example `deadline` or `restart_failed`).
        version: The candidate engine version (`X.Y.Z`).
        model: The model tag the event concerns, when it has one.
        check: The name of the verification check that failed, when it has one.
        attempts: How many attempts were made, when relevant.
        urgent: Whether to mark the comment urgent.

    Returns:
        The comment text, built from the fixed template for the event.

    Raises:
        ValueError: If the event is unknown or `version` is not a plain version string.
    """
    if event not in _EVENTS:
        raise ValueError(f"unknown event: {event!r}")
    text = _EVENTS[event].format(
        version=_version(version),
        model=_token(model) if model else "(none)",
        check=_token(check) if check else "(none)",
        attempts=_token(attempts) if attempts is not None else "several",
    )
    if urgent and not text.startswith("URGENT"):
        text = f"URGENT: {text}"
    return text + "\n"


def render_superseded_comment() -> str:
    """Render the comment left on an older pull request that a newer candidate replaces.

    Returns:
        Fixed text. It takes no input, so nothing from a log can reach it.
    """
    return (
        "A newer engine release was measured, so this pull request is closed and replaced by "
        "a newer one.\n"
    )


def render_reminder(expiry: date) -> str:
    """Render the token expiry reminder comment, which holds only the date.

    Arguments:
        expiry: The token's expiry date.

    Returns:
        The comment text.
    """
    return (
        f"The autobump token expires on {expiry.isoformat()}. "
        f"Run `{CLI} set-token` with a new token before then.\n"
    )


def render_needs_review_comment() -> str:
    """Render the comment left when `main` changed a measured file under an open pull request.

    Returns:
        Fixed text. It takes no input, so nothing from a log can reach it.
    """
    return (
        "The main branch changed a file this pull request measured, so the measurements may no "
        "longer match. The pending merge is cancelled and a person needs to review this pull "
        "request.\n"
    )


def render_stale_comment() -> str:
    """Render the comment left once on a pull request with failing or pending checks after 5 days.

    Returns:
        Fixed text. It takes no input, so nothing from a log can reach it.
    """
    return (
        "This pull request has been open for more than 5 days with failing or pending checks. "
        "It is listed in the attention issue.\n"
    )


# ---------------------------------------------------------------------------
# Typed notices for the attention issue (reason codes sent through `env.notify`)
# ---------------------------------------------------------------------------

_NOTICES: dict[str, str] = {
    "needs_review": "An autobump pull request needs review: a guard tripped, or the main branch "
    "changed a measured file under it. See the pull request.",
    "stale_pr": "An autobump pull request has been open for more than 5 days with failing or "
    "pending checks.",
    "settings_mismatch": "The suite settings differ from the reference baselines, so the run "
    "stopped before it touched any agent. Autobump is paused until a person clears the paused "
    "file.",
    "state_corrupt": "The autobump state file could not be read. Autobump is paused until a "
    "person looks at it.",
    "worktree_failed": "The clean worktree for the run could not be made. The version is marked "
    "attempted and no agent was stopped.",
    "lock_lost": "The run lost its lock while it was running. The version is marked attempted "
    "and nothing more was touched.",
    "engine_signature_changed": "The new engine's code signature state or team id differs from "
    "the previous one. The run continued. Check the install notes before merging.",
    "restore_failed": "URGENT: the live engine and agents could not be restored after a "
    "measurement window. The phone has no brain until they are back. Autobump is paused.",
    "restart_failed": "URGENT: the agents did not restart after a run. The phone has no brain "
    "until they are back. Autobump is paused.",
    "switch_failed": "The engine switch failed verification and was rolled back to the previous "
    "version. Autobump is paused. Revert the pin pull request or fix forward, then clear the "
    "paused file.",
    "rollback_failed": "URGENT: the engine switch failed and the rollback did not verify. The "
    "phone may have no brain. Autobump is paused.",
    "token_failure": "GitHub rejected the token, or it has no readable expiry, or it has "
    f"expired. Run `{CLI} set-token` with a new token, then clear the paused file.",
    "manual": "Autobump was paused by hand, for example after a manual rollback. Clear the "
    "paused file when ready.",
}
NOTICE_CODES: tuple[str, ...] = tuple(_NOTICES)
GENERIC_NOTICE = (
    "Autobump reported an event this version has no text for. Check the log on the mini.\n"
)


def render_notice(reason: str) -> str:
    """Render the fixed comment for a reason code sent through `env.notify`.

    Arguments:
        reason: A reason code. An unknown code gets the generic notice, never its own text.

    Returns:
        The comment text.
    """
    text = _NOTICES.get(reason)
    return GENERIC_NOTICE if text is None else text + "\n"
