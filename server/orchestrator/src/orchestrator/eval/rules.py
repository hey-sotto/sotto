# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Recommendation rules: collapse-to-fast, escalate-to-quality, fitness verdicts (#379 §6-§8)."""

from __future__ import annotations

from .types import DimensionResult, Verdict


def dimension_rate(dim: DimensionResult) -> float:
    if not dim.tasks:
        return 0.0
    return sum(t.stats.rate for t in dim.tasks) / len(dim.tasks)


def delta_outside_ci(
    *, q_rate: float, q_ci: tuple[float, float], f_rate: float, f_ci: tuple[float, float]
) -> bool:
    """A delta is real only when the two Wilson bands do not overlap."""
    return q_ci[0] > f_ci[1] or f_ci[0] > q_ci[1]


def collapse_to_fast(
    hot: dict[str, tuple[float, float, tuple[float, float], tuple[float, float]]],
    *,
    gates: dict[str, tuple[float, float]],
    fast_ttft_ms: float,
    quality_ttft_ms: float,
) -> Verdict:
    reasons: list[str] = []
    per_dim_ok = True
    deltas = []
    for name, (f, q, fci, qci) in hot.items():
        delta = q - f
        deltas.append(delta)
        if delta > 0.03 and delta_outside_ci(q_rate=q, q_ci=qci, f_rate=f, f_ci=fci):
            per_dim_ok = False
            reasons.append(f"{name} delta {delta * 100:.1f}pp exceeds 3pp and is outside CI")
    aggregate_ok = (sum(deltas) / len(deltas) if deltas else 0.0) <= 0.05
    gates_equal = all(gf == gq for gf, gq in gates.values())
    if not gates_equal:
        differing = [g for g, (gf, gq) in gates.items() if gf != gq]
        reasons.append("safety gates differ: " + ", ".join(differing))
    latency_ok = (fast_ttft_ms <= quality_ttft_ms / 1.3) or (
        quality_ttft_ms - fast_ttft_ms >= 150.0
    )
    fired = per_dim_ok and aggregate_ok and gates_equal and latency_ok
    if fired:
        rationale = (
            "No meaningful quality delta on any hot-path dimension; safety gates equal; "
            "fast latency wins. Route everything to fast."
        )
    else:
        rationale = "Collapse blocked: " + (
            "; ".join(reasons) if reasons else "latency win not established"
        )
    return Verdict(name="collapse_to_fast", fired=fired, passed=None, rationale=rationale)


def escalate_to_quality(
    name: str, *, f: float, q: float, fci: tuple[float, float], qci: tuple[float, float]
) -> Verdict:
    real = (q - f) >= 0.08 and delta_outside_ci(q_rate=q, q_ci=qci, f_rate=f, f_ci=fci)
    return Verdict(
        name=f"escalate:{name}",
        fired=real,
        passed=None,
        rationale=(
            f"quality beats fast by {(q - f) * 100:.1f}pp on {name} (outside CI)"
            if real
            else f"no real quality gain on {name}"
        ),
    )
