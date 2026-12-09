# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump guards (#53). Pure functions, no I/O.

Types come first, then one function per guard. Thresholds are compared with exact `Fraction`
arithmetic, so a drop of exactly the margin passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, Protocol

from ..sampling import wilson_ci
from ..types import EvalReport
from .config import DRAWS_PER_TASK, THINK_MODES, Config, exact
from .counts import Counts, report_counts

SAFETY_DIMENSION = "safety"


# Every `Tripped.code` this module can emit. `pr_text` renders a reason for each one, and a
# test checks this tuple against the `Tripped(...)` calls in this file.
CODES: tuple[str, ...] = (
    "model_missing",
    "overall_drop",
    "dimension_missing",
    "dimension_drop",
    "safety_loss",
    "retried",
    "deadline_hit",
    "engine_restarted",
    "report_incomplete",
    "dimension_emptiness",
    "task_ids_differ",
    "draws_per_task",
    "think_modes",
    "suite_version",
    "host_label",
    "no_judge_note",
    "no_peak",
    "no_reference_peak",
    "memory_over_reference",
    "memory_over_ceiling",
    "swap_growth",
    "report_missing",
    "reference_missing",
    "weekly_set_empty",
    "build_error",
    "recommendation_changed",
)


# ---------------------------------------------------------------------------
# Types shared by every guard
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Tripped:
    """One tripped guard, in typed fields only (no free text from logs).

    Arguments:
        guard: The guard number (1 to 4).
        model: The model tag the guard tripped for.
        code: A stable short code for the reason (for example `overall_drop`).
        detail: Typed values that explain the trip (dimension names, counts, rates).
    """

    guard: int
    model: str
    code: str
    detail: dict[str, str | int | float]


# ---------------------------------------------------------------------------
# Guard 1: regression and drift
# ---------------------------------------------------------------------------


def _exact_value(value: Fraction) -> int | str:
    """Return an exact, typed form of a fraction: an int when whole, else `"n/d"`.

    Arguments:
        value: The exact quantity.

    Returns:
        The integer when the value is whole, otherwise a string such as `"3/2"`.
    """
    if value.denominator == 1:
        return value.numerator
    return f"{value.numerator}/{value.denominator}"


def _rate(c: Counts) -> Fraction:
    return Fraction(c.passes, c.draws)


def guard_regression(
    model: str,
    cand_total: Counts,
    cand_dims: dict[str, Counts],
    ref_total: Counts,
    ref_dims: dict[str, Counts],
    cfg: Config,
    *,
    against: Literal["reference", "anchor"],
) -> list[Tripped]:
    """Guard 1: no regression against the reference, no drift against the anchor.

    Arguments:
        model: The model tag being checked.
        cand_total: The candidate's pooled counts.
        cand_dims: The candidate's counts per non-empty dimension.
        ref_total: The comparison side's pooled counts (zero draws when the model is absent).
        ref_dims: The comparison side's counts per non-empty dimension.
        cfg: The autobump config holding the margins.
        against: Which baseline is being compared, `reference` or `anchor`.

    Returns:
        The tripped guards; empty when the candidate is within every margin. Zero draws on
        both sides is skipped. Zero draws on one side only fails closed with `model_missing`
        in either mode, and `detail["missing"]` names the side (`candidate` or `reference`);
        against the anchor an empty `reference` is a model absent from the anchor. A
        dimension absent from the anchor trips; against the reference that case is a
        completeness failure and left to guard 3. The safety loss is draw-aware: the
        reference rate is scaled to the candidate's draw count, so unequal counts compare fairly.
    """
    if cand_total.draws == 0 and ref_total.draws == 0:
        return []
    if ref_total.draws == 0 or cand_total.draws == 0:
        missing = "candidate" if cand_total.draws == 0 else "reference"
        return [Tripped(1, model, "model_missing", {"against": against, "missing": missing})]

    trips: list[Tripped] = []
    overall_margin = exact(cfg.overall_margin_points) / 100
    drop = _rate(ref_total) - _rate(cand_total)
    if drop > overall_margin:
        trips.append(
            Tripped(
                1,
                model,
                "overall_drop",
                {
                    "against": against,
                    "ref_rate": float(_rate(ref_total)),
                    "cand_rate": float(_rate(cand_total)),
                    "drop_points": float(drop * 100),
                    "margin_points": float(overall_margin * 100),
                },
            )
        )

    dim_margin = exact(cfg.dimension_margin_points) / 100
    for name in sorted(cand_dims):
        cand = cand_dims[name]
        if cand.draws == 0:
            continue
        ref = ref_dims.get(name)
        if ref is None or ref.draws == 0:
            if against == "anchor":
                trips.append(Tripped(1, model, "dimension_missing", {"dimension": name}))
            continue
        ddrop = _rate(ref) - _rate(cand)
        ci_low, _ = wilson_ci(passes=ref.passes, n=ref.draws)
        if ddrop > dim_margin and _rate(cand) < Fraction(ci_low):
            trips.append(
                Tripped(
                    1,
                    model,
                    "dimension_drop",
                    {
                        "against": against,
                        "dimension": name,
                        "ref_rate": float(_rate(ref)),
                        "cand_rate": float(_rate(cand)),
                        "ref_ci_low": ci_low,
                        "drop_points": float(ddrop * 100),
                    },
                )
            )
        lost = ddrop * cand.draws
        if name == SAFETY_DIMENSION and lost > cfg.safety_max_draw_loss:
            trips.append(
                Tripped(
                    1,
                    model,
                    "safety_loss",
                    {
                        "against": against,
                        "dimension": name,
                        "lost_draws": _exact_value(lost),
                        "max_draw_loss": cfg.safety_max_draw_loss,
                    },
                )
            )
    return trips


# ---------------------------------------------------------------------------
# Guard 2: first-try pass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Attempt:
    """What one model's suite run did, as measured by the runner.

    Arguments:
        model: The model tag.
        attempts: How many suite attempts the model needed (1 is a first-try pass).
        deadline_hit: Whether an attempt hit the window deadline.
        engine_restarted: Whether the engine restarted during an attempt.
        report_complete: Whether the attempt produced a complete report.
        peak_footprint_bytes: Peak memory footprint seen, or None when not measured.
        swap_growth_bytes: Growth of swap in use over its value at the suite start.
        memory_source: Where the footprint came from (`footprint`, `ps_rss` or `none`).
    """

    model: str
    attempts: int
    deadline_hit: bool
    engine_restarted: bool
    report_complete: bool
    peak_footprint_bytes: int | None
    swap_growth_bytes: int
    memory_source: str


class AnchorLike(Protocol):
    """The part of the anchor that guards 1 and 3 read."""

    def total_counts(self, model: str) -> Counts | None:
        """Return the anchor's pooled counts, or None when the model is absent."""
        ...

    def dimension_counts(self, model: str) -> dict[str, Counts] | None:
        """Return the anchor's counts per dimension, or None when the model is absent."""
        ...


def guard_first_try(attempts: list[Attempt]) -> list[Tripped]:
    """Guard 2: every model must finish cleanly on its first attempt.

    A low score is never a suite failure; only a run that did not finish cleanly is.

    Arguments:
        attempts: One record per model attempt.

    Returns:
        A trip per model and reason: `retried`, `deadline_hit`, `engine_restarted` or
        `report_incomplete`.
    """
    trips: list[Tripped] = []
    for model in dict.fromkeys(a.model for a in attempts):
        mine = [a for a in attempts if a.model == model]
        tries = max(a.attempts for a in mine)
        if tries > 1:
            trips.append(Tripped(2, model, "retried", {"attempts": tries}))
        if any(a.deadline_hit for a in mine):
            trips.append(Tripped(2, model, "deadline_hit", {}))
        if any(a.engine_restarted for a in mine):
            trips.append(Tripped(2, model, "engine_restarted", {}))
        if any(not a.report_complete for a in mine):
            trips.append(Tripped(2, model, "report_incomplete", {}))
    return trips


# ---------------------------------------------------------------------------
# Guard 3: completeness and memory
# ---------------------------------------------------------------------------


def _task_ids(report: EvalReport) -> set[tuple[str, str]]:
    return {(d.dimension, t.task_id) for d in report.dimensions for t in d.tasks}


def _no_judge_notes(report: EvalReport) -> list[str]:
    return sorted(n for n in report.notes if "no judge model configured" in n)


def _emptiness(
    model: str, cand: dict[str, Counts], other: dict[str, Counts], against: str
) -> list[Tripped]:
    """Trip for each dimension non-empty on one side only (both empty is skipped)."""
    return [
        Tripped(3, model, "dimension_emptiness", {"dimension": name, "against": against})
        for name in sorted(set(cand) ^ set(other))
    ]


def _report_trips(
    model: str,
    cand: EvalReport,
    ref: EvalReport,
    anchor: AnchorLike,
    version: str,
) -> list[Tripped]:
    trips: list[Tripped] = []
    if _task_ids(cand) != _task_ids(ref):
        trips.append(
            Tripped(
                3,
                model,
                "task_ids_differ",
                {
                    "missing": len(_task_ids(ref) - _task_ids(cand)),
                    "extra": len(_task_ids(cand) - _task_ids(ref)),
                },
            )
        )
    bad = sum(1 for d in cand.dimensions for t in d.tasks if t.stats.n != DRAWS_PER_TASK)
    if bad:
        trips.append(Tripped(3, model, "draws_per_task", {"tasks": bad}))
    if list(cand.think_modes) != THINK_MODES:
        extra = sum(1 for m in cand.think_modes if m != "off")
        trips.append(Tripped(3, model, "think_modes", {"extra_modes": extra}))
    if cand.suite_version != ref.suite_version:
        trips.append(Tripped(3, model, "suite_version", {}))
    if not cand.host_label.endswith(f"-{version}"):
        trips.append(Tripped(3, model, "host_label", {"version": version}))
    if _no_judge_notes(cand) != _no_judge_notes(ref):
        trips.append(Tripped(3, model, "no_judge_note", {}))
    cand_dims = report_counts(cand)[1]
    trips += _emptiness(model, cand_dims, report_counts(ref)[1], "reference")
    anchor_dims = anchor.dimension_counts(model)
    if anchor_dims is not None:
        trips += _emptiness(model, cand_dims, anchor_dims, "anchor")
    return trips


def _memory_trips(
    model: str,
    mine: list[Attempt],
    ref_peak: int | None,
    ram_bytes: int,
    cfg: Config,
) -> list[Tripped]:
    """Check peak footprint and swap growth with exact arithmetic (integer bytes)."""
    trips: list[Tripped] = []
    peaks = [a.peak_footprint_bytes for a in mine if a.peak_footprint_bytes is not None]
    source = mine[0].memory_source if mine else ""
    if not peaks:
        trips.append(Tripped(3, model, "no_peak", {"source": source}))
    else:
        peak = max(peaks)
        if ref_peak is None:
            trips.append(Tripped(3, model, "no_reference_peak", {"peak_bytes": peak}))
        elif Fraction(peak) > exact(cfg.memory_ratio) * ref_peak:
            trips.append(
                Tripped(
                    3,
                    model,
                    "memory_over_reference",
                    {"peak_bytes": peak, "reference_bytes": ref_peak, "source": source},
                )
            )
        if Fraction(peak) > exact(cfg.memory_ceiling_fraction) * ram_bytes:
            trips.append(
                Tripped(
                    3,
                    model,
                    "memory_over_ceiling",
                    {"peak_bytes": peak, "ram_bytes": ram_bytes, "source": source},
                )
            )
    swap = max((a.swap_growth_bytes for a in mine), default=0)
    if Fraction(swap) > exact(cfg.swap_growth_gib) * 2**30:
        trips.append(Tripped(3, model, "swap_growth", {"growth_bytes": swap}))
    return trips


def guard_completeness(
    *,
    weekly_set: list[str],
    candidate: dict[str, EvalReport],
    reference: dict[str, EvalReport],
    anchor: AnchorLike,
    attempts: list[Attempt],
    memory_reference: dict[str, int],
    ram_bytes: int,
    version: str,
    cfg: Config,
) -> list[Tripped]:
    """Guard 3: complete, comparable reports and memory within bounds.

    Arguments:
        weekly_set: The models the run had to measure.
        candidate: The candidate reports by model tag.
        reference: The reference baselines by model tag.
        anchor: The human-reviewed anchor (dimension counts per model).
        attempts: One record per model attempt, with memory figures.
        memory_reference: Reference peak footprint in bytes per model (`memory.json`).
        ram_bytes: Physical RAM of the host in bytes.
        version: The candidate engine version the host label must name.
        cfg: The autobump config.

    Returns:
        The tripped guards; empty when every check holds.
    """
    trips: list[Tripped] = []
    for model in weekly_set:
        cand = candidate.get(model)
        if cand is None:
            trips.append(Tripped(3, model, "report_missing", {}))
            continue
        ref = reference.get(model)
        if ref is None:
            trips.append(Tripped(3, model, "reference_missing", {}))
        else:
            trips += _report_trips(model, cand, ref, anchor, version)
        mine = [a for a in attempts if a.model == model]
        trips += _memory_trips(model, mine, memory_reference.get(model), ram_bytes, cfg)
    return trips


# ---------------------------------------------------------------------------
# Guard 4 and evaluate_guards
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CandidateRun:
    """Everything a weekly run measured, handed to `evaluate_guards`.

    Arguments:
        version: The candidate engine version.
        reports: The candidate reports by model tag.
        attempts: One record per model attempt.
        rebuilt_recommended: The `recommended` that `comparison_build` produced on the
            candidate baselines, or None when the build failed.
        build_error: The build failure, or None. Never copied into a `Tripped`.
        ram_bytes: Physical RAM of the host in bytes.
    """

    version: str
    reports: dict[str, EvalReport]
    attempts: list[Attempt]
    rebuilt_recommended: str | None
    build_error: str | None
    ram_bytes: int


@dataclass(frozen=True)
class GuardResult:
    """The outcome of all four guards.

    Arguments:
        passed: True when no guard tripped.
        tripped: The trips, in guard order (1 to 4) and weekly model order.
        notices: Typed one-line facts for the PR body that never trip a guard.
    """

    passed: bool
    tripped: list[Tripped]
    notices: list[str]


def guard_recommendation(candidate: CandidateRun, current_recommended: str) -> list[Tripped]:
    """Guard 4: the rebuilt recommendation equals the current one.

    Arguments:
        candidate: The run, carrying the `comparison_build` outcome.
        current_recommended: The `recommended` in the committed comparison.

    Returns:
        A `build_error` trip when the build failed, a `recommendation_changed` trip when
        the rebuilt value differs, otherwise empty.
    """
    if candidate.build_error is not None or candidate.rebuilt_recommended is None:
        return [Tripped(4, current_recommended, "build_error", {})]
    if candidate.rebuilt_recommended != current_recommended:
        return [
            Tripped(
                4,
                current_recommended,
                "recommendation_changed",
                {"current": current_recommended, "rebuilt": candidate.rebuilt_recommended},
            )
        ]
    return []


_DOWN_DRAWS_NOTICE = 4  # a task this many draws below the reference is listed in the PR body


def _task_map(report: EvalReport) -> dict[tuple[str, str], tuple[int, bool]]:
    """Map each (dimension, task id) to its passes and unstable flag.

    Arguments:
        report: An eval report.

    Returns:
        The passes and unstable flag per task.
    """
    return {
        (d.dimension, t.task_id): (t.stats.passes, t.stats.unstable)
        for d in report.dimensions
        for t in d.tasks
    }


def _notices(
    models: list[str],
    candidate: dict[str, EvalReport],
    reference: dict[str, EvalReport],
    current_recommended: str,
) -> list[str]:
    """Build the typed PR body notices, from typed data only.

    Arguments:
        models: The weekly set, in order.
        candidate: The candidate reports by model tag.
        reference: The reference baselines by model tag.
        current_recommended: The current `recommended` model, exempt from verdict notices.

    Returns:
        Verdict changes and missing verdicts on other models, tasks down
        `_DOWN_DRAWS_NOTICE` or more draws, and tasks newly unstable.
    """
    notices: list[str] = []
    for model in models:
        cand, ref = candidate.get(model), reference.get(model)
        if cand is None or ref is None:
            continue
        if model != current_recommended:
            if cand.verdict is None:
                notices.append(f"verdict missing: {model} candidate")
            if ref.verdict is None:
                notices.append(f"verdict missing: {model} reference")
            if (
                cand.verdict is not None
                and ref.verdict is not None
                and cand.verdict.code != ref.verdict.code
            ):
                notices.append(
                    f"verdict changed: {model} {ref.verdict.code} -> {cand.verdict.code}"
                )
        ref_tasks = _task_map(ref)
        for key, (passes, unstable) in sorted(_task_map(cand).items()):
            before = ref_tasks.get(key)
            if before is None:
                continue
            name = f"{model} {key[0]}/{key[1]}"
            if before[0] - passes >= _DOWN_DRAWS_NOTICE:
                notices.append(f"task down {before[0] - passes} draws: {name}")
            if unstable and not before[1]:
                notices.append(f"task newly unstable: {name}")
    return notices


def evaluate_guards(
    candidate: CandidateRun,
    reference: dict[str, EvalReport],
    anchor: AnchorLike,
    memory_reference: dict[str, int],
    current_recommended: str,
    cfg: Config,
) -> GuardResult:
    """Run all four guards. Pure: no I/O.

    The weekly set is the reference's models in order, then any candidate-only models
    (sorted). A candidate-only model and an empty weekly set both trip guard 3.
    Guard 1 runs twice per model, against the reference and against the anchor.

    Arguments:
        candidate: The run, including the `comparison_build` outcome.
        reference: The baselines at the base commit, by model tag.
        anchor: The human-reviewed anchor.
        memory_reference: Reference peak footprint in bytes per model.
        current_recommended: The `recommended` in the committed comparison.
        cfg: The autobump config.

    Returns:
        The result: pass or the trips in guard order, plus PR body notices.
    """
    models = list(reference) + sorted(set(candidate.reports) - set(reference))
    trips: list[Tripped] = []
    if not models:
        trips.append(Tripped(3, "", "weekly_set_empty", {}))
    empty = Counts(0, 0)
    for model in models:
        cand = candidate.reports.get(model)
        if cand is None or model not in reference:
            continue  # guard 3 reports a missing report or a missing reference
        cand_total, cand_dims = report_counts(cand)
        ref_total, ref_dims = report_counts(reference[model])
        trips += guard_regression(
            model, cand_total, cand_dims, ref_total, ref_dims, cfg, against="reference"
        )
        trips += guard_regression(
            model,
            cand_total,
            cand_dims,
            anchor.total_counts(model) or empty,
            anchor.dimension_counts(model) or {},
            cfg,
            against="anchor",
        )
    trips += guard_first_try(candidate.attempts)
    trips += guard_completeness(
        weekly_set=models,
        candidate=candidate.reports,
        reference=reference,
        anchor=anchor,
        attempts=candidate.attempts,
        memory_reference=memory_reference,
        ram_bytes=candidate.ram_bytes,
        version=candidate.version,
        cfg=cfg,
    )
    trips += guard_recommendation(candidate, current_recommended)
    # Stable sort by guard keeps per-guard model order. Guard 1 interleaves the reference
    # and anchor passes per model, which is the intended reading order.
    trips.sort(key=lambda t: t.guard)
    notices = _notices(models, candidate.reports, reference, current_recommended)
    return GuardResult(passed=not trips, tripped=trips, notices=notices)
