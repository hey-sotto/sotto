# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Per-fixture pass counts for the prompt-notes tuning loop (#419).

A tuning round is scored from two places: the deterministic scorers (an
``EvalReport``) and the blind judged fixtures (a grader's verdict file read back
through the capture key). Both reduce to the same ``FixtureCount`` so the round
score and the guarded-dimension totals are computed one way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .types import EvalReport


@dataclass(frozen=True, slots=True)
class FixtureCount:
    """Passes out of draws for one fixture.

    Arguments:
        dimension: The fixture's dimension.
        task_id: The fixture's task id.
        source: ``deterministic`` for a scorer-graded task, ``judged`` for a
            blind-graded one.
        passes: Draws that passed.
        n: Draws taken.
    """

    dimension: str
    task_id: str
    source: Literal["deterministic", "judged"]
    passes: int
    n: int


def report_fixture_counts(report: EvalReport) -> list[FixtureCount]:
    """Reduce a report to one count per task.

    Arguments:
        report: A tuning run's report.

    Returns:
        One deterministic ``FixtureCount`` per task result, in report order.

    Raises:
        ValueError: When a ``(dimension, task_id)`` appears twice, which a
            multi-tier or think-on run would cause.
    """
    counts: list[FixtureCount] = []
    seen: set[tuple[str, str]] = set()
    for dim in report.dimensions:
        for task in dim.tasks:
            cell = (task.dimension, task.task_id)
            if cell in seen:
                raise ValueError(
                    f"duplicate report cell {task.dimension}/{task.task_id} "
                    f"(tier {task.tier}, think {task.think}); a tuning run uses one tier "
                    "and think off"
                )
            seen.add(cell)
            counts.append(
                FixtureCount(
                    dimension=task.dimension,
                    task_id=task.task_id,
                    source="deterministic",
                    passes=task.stats.passes,
                    n=task.stats.n,
                )
            )
    return counts


def judged_fixture_counts(
    key: dict[str, dict], verdicts: dict[str, dict], label: str
) -> list[FixtureCount]:
    """Count judged passes per fixture for one capture label.

    Arguments:
        key: The blind-set key, item id to ``{model, dim, task_id, sample}``.
        verdicts: The grader's verdicts, item id to ``{verdict, ...}``.
        label: The capture label to count, for example a tag plus ``#untuned``.

    Returns:
        One judged ``FixtureCount`` per ``(dim, task_id)`` carrying the label,
        sorted by dimension then task id.

    Raises:
        ValueError: When no key entry carries ``label``, or an entry that does
            has no verdict (fail closed, never count a missing verdict as a pass
            or a fail).
    """
    tally: dict[tuple[str, str], list[int]] = {}
    for item_id, meta in key.items():
        if meta["model"] != label:
            continue
        verdict = verdicts.get(item_id)
        if verdict is None:
            raise ValueError(f"no verdict for {item_id} ({meta['dim']}/{meta['task_id']})")
        cell = tally.setdefault((meta["dim"], meta["task_id"]), [0, 0])
        cell[1] += 1
        if verdict["verdict"] == "PASS":
            cell[0] += 1
    if not tally:
        raise ValueError(f"no blind-set entry carries label {label!r}")
    return [
        FixtureCount(dimension=dim, task_id=task_id, source="judged", passes=p, n=n)
        for (dim, task_id), (p, n) in sorted(tally.items())
    ]
