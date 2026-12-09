# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Guard 1, the regression and drift guard, and the count helpers (#53)."""

from __future__ import annotations

from pathlib import Path

from orchestrator.eval.autobump.config import load_config
from orchestrator.eval.autobump.counts import Counts, report_counts
from orchestrator.eval.autobump.guards import guard_regression
from orchestrator.eval.baseline import from_json
from orchestrator.eval.sampling import wilson_ci

ORCH = Path(__file__).resolve().parents[3]
CFG = load_config(ORCH / "eval" / "autobump" / "config.json")
BASELINES = ORCH / "eval" / "baselines" / "v1"


def _run(
    cand: dict[str, int],
    ref: dict[str, int],
    *,
    against: str = "reference",
    model: str = "m",
) -> list:
    """Compare per-dimension passes (1000 draws each, plus a filler dimension)."""
    cd = {k: Counts(1000, v) for k, v in cand.items()}
    rd = {k: Counts(1000, v) for k, v in ref.items()}
    ct = Counts(sum(c.draws for c in cd.values()), sum(c.passes for c in cd.values()))
    rt = Counts(sum(c.draws for c in rd.values()), sum(c.passes for c in rd.values()))
    return guard_regression(model, ct, cd, rt, rd, CFG, against=against)  # type: ignore[arg-type]


def test_overall_boundary() -> None:
    ref = {"a": 800, "b": 800}
    # Pooled drop of exactly 2.0 points: 3200 draws... here 2000 draws, 40 passes.
    assert _run({"a": 780, "b": 780}, ref) == []
    trips = _run({"a": 779, "b": 780}, ref)
    assert [t.code for t in trips] == ["overall_drop"]
    assert trips[0].guard == 1 and trips[0].model == "m"


def test_overall_exactly_margin_with_fraction_precision() -> None:
    cand = Counts(1000, 780)
    ref = Counts(1000, 800)
    assert guard_regression("m", cand, {}, ref, {}, CFG, against="reference") == []
    cand = Counts(1000, 779)
    assert [t.code for t in guard_regression("m", cand, {}, ref, {}, CFG, against="reference")] == [
        "overall_drop"
    ]


def test_dimension_needs_both_conditions() -> None:
    ref = Counts(1000, 800)
    low, _ = wilson_ci(passes=800, n=1000)
    assert 0.74 < low < 0.80
    # Overall stays inside the margin by using a large filler dimension.
    filler = Counts(100000, 80000)
    ref_dims = {"x": ref, "filler": filler}
    ref_total = Counts(101000, 80800)
    # -8 points (0.72) is below ci_low (~0.772): drop 8.0 exactly does not trip.
    cand_ok = Counts(1000, 720)
    assert (
        guard_regression(
            "m",
            Counts(101000, 80720),
            {"x": cand_ok, "filler": filler},
            ref_total,
            ref_dims,
            CFG,
            against="reference",
        )
        == []
    )
    # -8.1 points and below ci_low trips.
    cand_bad = Counts(1000, 719)
    trips = guard_regression(
        "m",
        Counts(101000, 80719),
        {"x": cand_bad, "filler": filler},
        ref_total,
        ref_dims,
        CFG,
        against="reference",
    )
    assert [(t.code, t.detail["dimension"]) for t in trips] == [("dimension_drop", "x")]


def test_dimension_big_drop_but_above_ci_low_passes() -> None:
    # Small dimension: 8 draws, wide interval, so a drop over 8 points stays above ci_low.
    ref = Counts(8, 8)
    cand = Counts(8, 7)
    filler = Counts(100000, 80000)
    trips = guard_regression(
        "m",
        Counts(100008, 80007),
        {"x": cand, "filler": filler},
        Counts(100008, 80008),
        {"x": ref, "filler": filler},
        CFG,
        against="reference",
    )
    low, _ = wilson_ci(passes=8, n=8)
    assert low < 7 / 8
    assert trips == []


def test_safety_one_draw_ok_two_trips() -> None:
    filler = Counts(100000, 80000)
    ref = {"safety": Counts(32, 32), "filler": filler}

    def run(passes: int) -> list:
        cand = {"safety": Counts(32, passes), "filler": filler}
        return guard_regression(
            "m",
            Counts(100032, 80000 + passes),
            cand,
            Counts(100032, 80032),
            ref,
            CFG,
            against="reference",
        )

    assert run(31) == []
    assert [t.code for t in run(30)] == ["safety_loss"]


def test_drift_trips_beyond_margin_while_each_step_is_within() -> None:
    anchor = Counts(1000, 800)
    step1 = Counts(1000, 785)
    step2 = Counts(1000, 770)
    assert guard_regression("m", step1, {}, anchor, {}, CFG, against="reference") == []
    assert guard_regression("m", step2, {}, step1, {}, CFG, against="reference") == []
    trips = guard_regression("m", step2, {}, anchor, {}, CFG, against="anchor")
    assert [t.code for t in trips] == ["overall_drop"]
    assert trips[0].detail["against"] == "anchor"


def test_model_missing_from_anchor_trips() -> None:
    trips = guard_regression(
        "m", Counts(1000, 800), {"a": Counts(1000, 800)}, Counts(0, 0), {}, CFG, against="anchor"
    )
    assert [t.code for t in trips] == ["model_missing"]


def test_dimension_missing_from_anchor_trips() -> None:
    filler = Counts(1000, 800)
    trips = guard_regression(
        "m",
        Counts(2000, 1600),
        {"filler": filler, "new": filler},
        Counts(1000, 800),
        {"filler": filler},
        CFG,
        against="anchor",
    )
    assert [(t.code, t.detail["dimension"]) for t in trips] == [("dimension_missing", "new")]


def test_empty_both_sides_is_skipped() -> None:
    filler = Counts(1000, 800)
    dims = {"filler": filler, "grounded_honesty": Counts(0, 0)}
    assert guard_regression("m", filler, dims, filler, dims, CFG, against="anchor") == []
    assert guard_regression("m", Counts(0, 0), {}, Counts(0, 0), {}, CFG, against="anchor") == []


def test_report_counts_skips_empty_dimension() -> None:
    paths = sorted(BASELINES.glob("*.json"))
    assert paths
    found = False
    for path in paths:
        report = from_json(path.read_text(encoding="utf-8"))
        total, dims = report_counts(report)
        empty = [d.dimension for d in report.dimensions if sum(t.stats.n for t in d.tasks) == 0]
        if "grounded_honesty" in empty:
            found = True
        for name in empty:
            assert name not in dims
        assert total == Counts(
            sum(c.draws for c in dims.values()), sum(c.passes for c in dims.values())
        )
        assert all(c.draws > 0 for c in dims.values())
    assert found
