# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump guards (#53). Pure functions, no I/O.

Types come first, then one function per guard. Thresholds are compared with exact `Fraction`
arithmetic, so a drop of exactly the margin passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from ..sampling import wilson_ci
from .config import Config, exact
from .counts import Counts

SAFETY_DIMENSION = "safety"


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
                        "lost_draws": float(lost),
                        "max_draw_loss": cfg.safety_max_draw_loss,
                    },
                )
            )
    return trips
