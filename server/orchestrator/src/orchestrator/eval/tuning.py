# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tuning-round logic for per-model prompt notes (#419).

Round 0 is a run with no notes; each later round runs the reviewer's latest notes.
A round is scored as the mean task pass rate on the tuning taskset, and the loop
keeps the best eligible round. Eligibility is a builder's guard: notes that already
cost a guarded (safety or truthfulness) total on the tuning set are not worth the
one acceptance shot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from ..agent import SYSTEM_PROMPT, render_context_block, render_turn_note
from ..prompt_notes import notes_sha256
from .capture import CaptureItem
from .compare import GUARDED_DIMENSIONS
from .fidelity import REFERENCE_NOW
from .fixture_counts import FixtureCount
from .types import EvalReport, EvalTask

TUNING_TASKSET = "tuning-v1"
TUNING_SAMPLES = 4
TUNING_TEMPERATURE = 0.7
TUNING_SEED = 7
MAX_REVISION_ROUNDS = 5

_MAX_FAILING_DRAWS = 3


@dataclass(slots=True)
class RoundRecord:
    """One tuning round's outcome.

    Arguments:
        round: The round number; 0 is the no-notes baseline.
        notes_sha256: The SHA-256 of the notes the round ran with, None for round 0.
        score: Mean task pass rate across the round's fixtures.
        guarded_passes: Total passes per guarded dimension.
        eligible: Whether the round may be chosen as the best.
    """

    round: int
    notes_sha256: str | None
    score: float
    guarded_passes: dict[str, int]
    eligible: bool


def tuning_score(counts: list[FixtureCount]) -> float:
    """Mean over fixtures of passes divided by draws.

    Arguments:
        counts: Deterministic and judged counts for one round.

    Returns:
        The mean task pass rate.

    Raises:
        ValueError: When there are no counts, or a ``(dimension, task_id)``
            appears more than once across sources.
    """
    if not counts:
        raise ValueError("no fixture counts to score")
    seen: set[tuple[str, str]] = set()
    for count in counts:
        cell = (count.dimension, count.task_id)
        if cell in seen:
            raise ValueError(f"duplicate fixture {count.dimension}/{count.task_id}")
        seen.add(cell)
    return sum(c.passes / c.n for c in counts) / len(counts)


def make_round_record(
    round: int, notes_text: str | None, counts: list[FixtureCount], baseline: RoundRecord | None
) -> RoundRecord:
    """Score a round and decide whether it is eligible.

    Arguments:
        round: The round number.
        notes_text: The notes the round ran with, None for the baseline.
        counts: The round's fixture counts.
        baseline: Round 0's record. Required for a later round.

    Returns:
        The round record. Round 0 is always eligible; a later round is eligible only
        when each guarded dimension's total passes is at least round 0's.

    Raises:
        ValueError: When a later round has no baseline, or the counts are invalid.
    """
    score = tuning_score(counts)
    guarded = {
        dim: sum(c.passes for c in counts if c.dimension == dim) for dim in GUARDED_DIMENSIONS
    }
    if round == 0:
        eligible = True
    elif baseline is None:
        raise ValueError("a revision round needs the round 0 baseline")
    else:
        eligible = all(guarded[d] >= baseline.guarded_passes.get(d, 0) for d in GUARDED_DIMENSIONS)
    return RoundRecord(
        round=round,
        notes_sha256=notes_sha256(notes_text) if notes_text is not None else None,
        score=score,
        guarded_passes=guarded,
        eligible=eligible,
    )


def best_round(rounds: list[RoundRecord]) -> RoundRecord:
    """The highest-scoring eligible round, ties to the lower round number.

    Arguments:
        rounds: Every round so far.

    Returns:
        The best eligible round.

    Raises:
        ValueError: When no round is eligible.
    """
    eligible = [r for r in rounds if r.eligible]
    if not eligible:
        raise ValueError("no eligible round")
    return min(eligible, key=lambda r: (-r.score, r.round))


def next_action(rounds: list[RoundRecord]) -> Literal["review", "stop"]:
    """Decide whether the loop asks the reviewer for another revision.

    Arguments:
        rounds: Every round so far, round 0 first.

    Returns:
        ``stop`` when the last round is the final allowed one, or is ineligible, or
        does not strictly beat the best eligible earlier score; otherwise ``review``.
        After round 0 alone the answer is always ``review``.
    """
    last = rounds[-1]
    if last.round == 0:
        return "review"
    if last.round >= MAX_REVISION_ROUNDS or not last.eligible:
        return "stop"
    earlier = best_round(rounds[:-1])
    return "review" if last.score > earlier.score else "stop"


def _fence(text: str) -> str:
    """Fence text so a backtick run inside it cannot close the block early."""
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}\n{text}\n{ticks}"


def _render_seeded(message: dict) -> str:
    line = f"- {message.get('role', '?')}: {message.get('content') or ''}".rstrip()
    if message.get("tool_calls"):
        line += f" tool_calls={json.dumps(message['tool_calls'], sort_keys=True)}"
    if message.get("tool_call_id"):
        line += f" (tool_call_id {message['tool_call_id']})"
    return line


def _render_task(
    task: EvalTask | None, dimension: str, task_id: str, passes: int, n: int
) -> list[str]:
    lines = [f"### {dimension}/{task_id}", ""]
    if task is None:
        lines += [f"Result: {passes}/{n}", "(task definition not available)"]
        return lines
    lines += [
        f"Channel: {task.channel}",
        f"Enabled tools: {', '.join(task.enabled_tools) or '(none)'}",
        f"Disabled tools: {', '.join(task.disabled_tools) or '(none)'}",
    ]
    if task.seeded_history:
        lines += ["Seeded turns:", *(_render_seeded(m) for m in task.seeded_history)]
    lines += [
        "User message:",
        _fence(task.user_message),
        f"Passes: {passes}/{n}",
        f"Scorer: {task.scorer}",
    ]
    return lines


def render_failures(
    report: EvalReport,
    judged: list[tuple[CaptureItem, dict]],
    tasks: dict[tuple[str, str], EvalTask],
) -> str:
    """Render the failing tuning tasks as Markdown for the notes reviewer.

    The reviewer sees each failing draw's reply in full plus the scorer's own
    ``detail``, so it can tell a scorer that fails an honest reply from a real model
    failure. Nothing names the model.

    Arguments:
        report: The round's deterministic report. Draws must have been kept.
        judged: Judged capture items with their grader verdict (``verdict``,
            ``analysis``). Only ``FAIL`` items are shown.
        tasks: The tuning taskset keyed by ``(dimension, task_id)``.

    Returns:
        Markdown sorted by ``(dimension, task_id)``; judged failures follow the same
        order within their dimension.
    """
    sections: list[tuple[tuple[str, str, int], list[str]]] = []
    for dim in report.dimensions:
        for result in dim.tasks:
            if result.stats.passes >= result.stats.n:
                continue
            lines = _render_task(
                tasks.get((result.dimension, result.task_id)),
                result.dimension,
                result.task_id,
                result.stats.passes,
                result.stats.n,
            )
            failing = [d for d in result.draws if not d.passed][:_MAX_FAILING_DRAWS]
            if not failing:
                lines.append("(failing draws were not kept)")
            for number, draw in enumerate(failing, start=1):
                lines += [
                    "",
                    f"Failing draw {number}:",
                    f"Scorer detail: {draw.detail or '(none)'}",
                    "Reply:",
                    _fence(draw.content),
                    "Tool calls:",
                    _fence(json.dumps(draw.tool_calls, indent=2, sort_keys=True)),
                ]
            sections.append(((result.dimension, result.task_id, 0), lines))
    for item, verdict in judged:
        if verdict.get("verdict") != "FAIL":
            continue
        lines = [
            f"### {item.dim}/{item.task_id} (judged, draw {item.sample})",
            "",
            "User message:",
            _fence(item.user),
            "Rubric:",
            _fence(item.rubric),
            "Reply:",
            _fence(item.reply),
            f"Grader analysis: {verdict.get('analysis', '')}",
        ]
        sections.append(((item.dim, item.task_id, item.sample + 1), lines))
    if not sections:
        return "# Failures\n\nNo failing tasks.\n"
    sections.sort(key=lambda s: s[0])
    body = "\n\n".join("\n".join(lines) for _, lines in sections)
    return f"# Failures\n\n{body}\n"


def render_core_prompt() -> str:
    """Render Sotto's core prompt for the reviewer to read.

    Returns:
        The persona, the context block and the two forms of the note that ends each
        user message, each labeled.
    """
    return (
        "# Sotto core prompt\n\n"
        "Every model gets these sections. The notes block is added after the persona.\n\n"
        f"## Persona\n\n{SYSTEM_PROMPT}\n\n"
        f"## Context block\n\n{render_context_block()}\n\n"
        "## Note at the end of each user message\n\n"
        f"Spoken: {render_turn_note(REFERENCE_NOW, voice=True)}\n"
        f"Shown: {render_turn_note(REFERENCE_NOW, voice=False)}\n"
    )
