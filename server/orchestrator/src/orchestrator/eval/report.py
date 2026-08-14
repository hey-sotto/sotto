# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Plain-text scorecard rendering for an EvalReport (#379 §9)."""

from __future__ import annotations

from .rules import dimension_rate, dimension_tier_rates
from .types import DimensionResult, EvalReport


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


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
    return _median(samples)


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
            lines.append(
                f"    - {task.task_id} ({task.tier}/{task.think}): "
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
