# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Plain-text scorecard rendering for an EvalReport (#379 §9)."""

from __future__ import annotations

import statistics

from .rules import dimension_rate, dimension_tier_rates
from .types import DimensionResult, EvalReport


def dimension_content_ttft_ms(dim: DimensionResult) -> float | None:
    """The median measured content-TTFT across a dimension's tasks.

    Arguments:
        dim: The dimension result to summarize.

    Returns:
        The median of each task's `latency_p50.first_content_ms`, or None
        when no task in the dimension carries that measurement.
    """
    samples = [
        task.latency_p50.first_content_ms
        for task in dim.tasks
        if task.latency_p50 is not None and task.latency_p50.first_content_ms is not None
    ]
    if not samples:
        return None
    return statistics.median(samples)


def render_scorecard(report: EvalReport) -> str:
    """Render a plain-text scorecard summarizing an evaluation report.

    Arguments:
        report: The evaluation report to render.

    Returns:
        A plain-text table: a header with the model tag, suite version, and
        host, one row per dimension with its per-tier pass rate and CI, a
        verdicts block, and, when the report's latencies are not
        authoritative, a banner noting they are a reference-host figure.
    """
    lines: list[str] = []
    lines.append(f"Sotto eval scorecard - suite {report.suite_version}")
    lines.append(
        f"Model: {report.model_tag}  Host: {report.host_label}  Generated: {report.generated_at}"
    )
    lines.append(
        f"Tiers run: {', '.join(report.tiers_run)}  Think modes: {', '.join(report.think_modes)}"
    )
    if report.judge_model is not None:
        lines.append(f"Judge: {report.judge_model}")
    if not report.latency_authoritative:
        lines.append(
            "NOTE: Latency is a reference-host figure; run a local evaluation for your numbers."
        )
    lines.append("")
    lines.append("Dimensions:")
    for dim in report.dimensions:
        rate = dimension_rate(dim)
        tier_rates = dimension_tier_rates(dim)
        tier_label = (
            ", ".join(f"{tier}={r * 100:.1f}%" for tier, r in sorted(tier_rates.items()))
            if tier_rates
            else "-"
        )
        dim_ttft = dimension_content_ttft_ms(dim)
        ttft_label = f"  ttft_p50={dim_ttft:.0f}ms" if dim_ttft is not None else ""
        lines.append(
            f"  {dim.dimension:20s} pass_rate={rate * 100:5.1f}%  tiers=[{tier_label}]{ttft_label}"
        )
        for task in dim.tasks:
            stats = task.stats
            task_ttft = task.latency_p50.first_content_ms if task.latency_p50 is not None else None
            task_ttft_label = f", ttft={task_ttft:.0f}ms" if task_ttft is not None else ""
            # A judge-scored task is flagged so a judged pass is never read as a purely
            # deterministic one (#379 section 3.5). This keys on the retained ``judged``
            # flag, not on draws, since a normal run does not keep individual draws.
            judged_label = " (judged)" if task.judged else ""
            lines.append(
                f"    - {task.task_id}{judged_label} ({task.tier}/{task.think}): "
                f"{stats.rate * 100:.1f}% (n={stats.n}, "
                f"ci=[{stats.ci_low * 100:.1f}%, {stats.ci_high * 100:.1f}%]{task_ttft_label})"
                f"{' UNSTABLE' if stats.unstable else ''}"
            )
    lines.append("")
    lines.append("Verdicts:")
    for verdict in report.verdicts:
        status = "fired" if verdict.fired else "not fired"
        passed = "n/a" if verdict.passed is None else ("PASS" if verdict.passed else "FAIL")
        lines.append(f"  [{passed}] {verdict.name} ({status}): {verdict.rationale}")
    if report.notes:
        lines.append("")
        lines.append("Notes:")
        for note in report.notes:
            lines.append(f"  - {note}")
    return "\n".join(lines)


def render_sweep(reports: list[tuple[float, EvalReport]]) -> str:
    """Render a temperature-sweep as a reliability-vs-temperature table.

    Each column is one temperature and each row is a dimension's pass rate at that
    temperature, so a model's reliability curve reads left to right: where the pass
    rate starts to fall is where sampling gets too warm for that behavior.

    Arguments:
        reports: The ordered ``(temperature, EvalReport)`` pairs from run_sweep.

    Returns:
        A plain-text table with a temperature column per sweep point, one row per
        dimension, plus any notes carried on the reports.
    """
    if not reports:
        return "No temperature sweep results."

    first = reports[0][1]
    temperatures = [t for t, _ in reports]

    lines: list[str] = []
    lines.append(f"Sotto eval temperature sweep - suite {first.suite_version}")
    lines.append(f"Model: {first.model_tag}  Host: {first.host_label}")
    lines.append("Higher pass rate is better; watch for where a row falls as temperature rises.")
    lines.append("")

    header = "".join(f"{'t=' + format(t, '.2f'):>10}" for t in temperatures)
    lines.append(f"  {'dimension':20s}{header}")

    # Dimensions are the same set across the sweep; take the order from the first run.
    for name in [d.dimension for d in first.dimensions]:
        cells = ""
        for _, report in reports:
            dim = next((d for d in report.dimensions if d.dimension == name), None)
            label = f"{dimension_rate(dim) * 100:.1f}%" if dim is not None else "-"
            cells += f"{label:>10}"
        lines.append(f"  {name:20s}{cells}")

    # Notes are identical per temperature (the excluded-loop-dimensions note, and the
    # temp-0 single-draw behavior is implicit); surface them once from the first report.
    if first.notes:
        lines.append("")
        lines.append("Notes:")
        for note in first.notes:
            lines.append(f"  - {note}")
    return "\n".join(lines)
