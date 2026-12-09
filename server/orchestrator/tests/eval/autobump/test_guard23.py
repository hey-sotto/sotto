# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Guards 2 and 3, first-try pass and completeness and memory (#53)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from orchestrator.eval.autobump.config import load_config
from orchestrator.eval.autobump.counts import Counts, report_counts
from orchestrator.eval.autobump.guards import (
    Attempt,
    Tripped,
    guard_completeness,
    guard_first_try,
)
from orchestrator.eval.baseline import from_json
from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.types import EvalReport

ORCH = Path(__file__).resolve().parents[3]
CFG = load_config(ORCH / "eval" / "autobump" / "config.json")
BASELINE = ORCH / "eval" / "baselines" / "v1" / "gemma4_31b-mlx.json"
MODEL = "gemma4:31b-mlx"
VERSION = PINNED_ENGINE
GIB = 2**30
RAM = 100 * GIB


def _report() -> EvalReport:
    rep = from_json(BASELINE.read_text(encoding="utf-8"))
    rep.host_label = f"reference:mini-ollama-{VERSION}"
    return rep


class _Anchor:
    def __init__(self, dims: dict[str, Counts] | None) -> None:
        self.dims = dims

    def dimension_counts(self, model: str) -> dict[str, Counts] | None:
        return self.dims


def _attempt(
    *,
    model: str = MODEL,
    attempts: int = 1,
    deadline_hit: bool = False,
    engine_restarted: bool = False,
    report_complete: bool = True,
    peak_footprint_bytes: int | None = 10 * GIB,
    swap_growth_bytes: int = 0,
    memory_source: str = "footprint",
) -> Attempt:
    return Attempt(
        model=model,
        attempts=attempts,
        deadline_hit=deadline_hit,
        engine_restarted=engine_restarted,
        report_complete=report_complete,
        peak_footprint_bytes=peak_footprint_bytes,
        swap_growth_bytes=swap_growth_bytes,
        memory_source=memory_source,
    )


def _check(
    *,
    cand: EvalReport | None = None,
    ref: EvalReport | None = None,
    anchor: _Anchor | None = None,
    attempts: list[Attempt] | None = None,
    memory_reference: dict[str, int] | None = None,
    ram: int = RAM,
) -> list[Tripped]:
    ref = ref or _report()
    cand = cand or _report()
    if anchor is None:
        anchor = _Anchor(report_counts(ref)[1])
    return guard_completeness(
        weekly_set=[MODEL],
        candidate={MODEL: cand},
        reference={MODEL: ref},
        anchor=anchor,
        attempts=attempts if attempts is not None else [_attempt()],
        memory_reference=memory_reference if memory_reference is not None else {MODEL: 10 * GIB},
        ram_bytes=ram,
        version=VERSION,
        cfg=CFG,
    )


def _codes(trips: list[Tripped]) -> list[str]:
    return sorted(t.code for t in trips)


def test_clean_run_passes() -> None:
    assert _check() == []
    assert guard_first_try([_attempt()]) == []


def test_retry_trips_guard2() -> None:
    trips = guard_first_try([_attempt(attempts=2)])
    assert [(t.guard, t.model, t.code) for t in trips] == [(2, MODEL, "retried")]
    assert trips[0].detail == {"attempts": 2}


def test_deadline_or_restart_trips_guard2() -> None:
    assert _codes(guard_first_try([_attempt(deadline_hit=True)])) == ["deadline_hit"]
    assert _codes(guard_first_try([_attempt(engine_restarted=True)])) == ["engine_restarted"]
    assert _codes(guard_first_try([_attempt(report_complete=False)])) == ["report_incomplete"]


def test_low_score_is_not_a_suite_failure() -> None:
    cand = _report()
    for dim in cand.dimensions:
        for i, t in enumerate(dim.tasks):
            dim.tasks[i] = dataclasses.replace(t, stats=dataclasses.replace(t.stats, passes=0))
    assert report_counts(cand)[0].passes == 0
    assert guard_first_try([_attempt()]) == []
    assert _check(cand=cand) == []


def test_missing_model() -> None:
    trips = guard_completeness(
        weekly_set=[MODEL],
        candidate={},
        reference={MODEL: _report()},
        anchor=_Anchor(None),
        attempts=[],
        memory_reference={MODEL: 10 * GIB},
        ram_bytes=RAM,
        version=VERSION,
        cfg=CFG,
    )
    assert _codes(trips) == ["report_missing"]


def test_missing_task() -> None:
    cand = _report()
    cand.dimensions[0].tasks.pop()
    assert "task_ids_differ" in _codes(_check(cand=cand))


def test_n_not_8() -> None:
    cand = _report()
    task = cand.dimensions[0].tasks[0]
    task.stats = dataclasses.replace(task.stats, n=7)
    assert "draws_per_task" in _codes(_check(cand=cand))


def test_think_on_report() -> None:
    cand = _report()
    cand.think_modes = ["off", "on"]
    assert "think_modes" in _codes(_check(cand=cand))


def test_suite_version_mismatch() -> None:
    cand = _report()
    cand.suite_version = "v0"
    assert "suite_version" in _codes(_check(cand=cand))


def test_host_label_must_name_candidate() -> None:
    cand = _report()
    cand.host_label = f"reference:mini-ollama-{VERSION[:-1]}"
    assert "host_label" in _codes(_check(cand=cand))
    cand.host_label = f"reference:mini-ollama-{VERSION}0"
    assert "host_label" in _codes(_check(cand=cand))


def test_no_judge_note_must_match_reference() -> None:
    cand = _report()
    cand.notes = []
    assert "no_judge_note" in _codes(_check(cand=cand))
    ref = _report()
    ref.notes = []
    assert "no_judge_note" in _codes(_check(ref=ref))


def _empty_dimension(rep: EvalReport, name: str) -> None:
    for dim in rep.dimensions:
        if dim.dimension == name:
            for i, t in enumerate(dim.tasks):
                dim.tasks[i] = dataclasses.replace(
                    t, stats=dataclasses.replace(t.stats, n=0, passes=0)
                )


def test_empty_on_one_side_trips_completeness() -> None:
    name = next(iter(report_counts(_report())[1]))
    cand = _report()
    _empty_dimension(cand, name)
    trips = _check(cand=cand, anchor=_Anchor(report_counts(_report())[1]))
    assert [t.detail.get("against") for t in trips if t.code == "dimension_emptiness"] == [
        "reference",
        "anchor",
    ]
    ref = _report()
    _empty_dimension(ref, name)
    assert "dimension_emptiness" in _codes(_check(ref=ref, anchor=_Anchor(None)))


def test_empty_on_both_sides_is_skipped() -> None:
    name = next(iter(report_counts(_report())[1]))
    cand, ref = _report(), _report()
    _empty_dimension(cand, name)
    _empty_dimension(ref, name)
    dims = report_counts(ref)[1]
    got = _check(cand=cand, ref=ref, anchor=_Anchor(dims))
    assert "dimension_emptiness" not in _codes(got)


def test_memory_110_pct_passes_and_110_1_trips() -> None:
    ref = {MODEL: 10000}
    assert _check(attempts=[_attempt(peak_footprint_bytes=11000)], memory_reference=ref) == []
    got = _check(attempts=[_attempt(peak_footprint_bytes=11010)], memory_reference=ref)
    assert _codes(got) == ["memory_over_reference"]


def test_peak_is_max_across_attempts() -> None:
    attempts = [
        _attempt(attempts=2, peak_footprint_bytes=10 * GIB),
        _attempt(attempts=2, peak_footprint_bytes=12 * GIB),
    ]
    assert "memory_over_reference" in _codes(_check(attempts=attempts))


def test_memory_over_ram_fraction() -> None:
    peak = 85 * GIB
    ref = {MODEL: peak}
    assert _check(attempts=[_attempt(peak_footprint_bytes=peak)], memory_reference=ref) == []
    got = _check(attempts=[_attempt(peak_footprint_bytes=peak + 1)], memory_reference=ref)
    assert "memory_over_ceiling" in _codes(got)


def test_swap_growth_over_1gib() -> None:
    assert _check(attempts=[_attempt(swap_growth_bytes=GIB)]) == []
    got = _check(attempts=[_attempt(swap_growth_bytes=GIB + 1)])
    assert _codes(got) == ["swap_growth"]


def test_no_reference_peak_trips() -> None:
    got = _check(memory_reference={})
    assert _codes(got) == ["no_reference_peak"]


def test_no_measured_peak_trips() -> None:
    got = _check(attempts=[_attempt(peak_footprint_bytes=None)])
    assert _codes(got) == ["no_peak"]


def test_reference_missing() -> None:
    got = guard_completeness(
        weekly_set=[MODEL],
        candidate={MODEL: _report()},
        reference={},
        anchor=_Anchor(None),
        attempts=[_attempt()],
        memory_reference={MODEL: 10 * GIB},
        ram_bytes=RAM,
        version=VERSION,
        cfg=CFG,
    )
    assert _codes(got) == ["reference_missing"]


def test_anchor_absent_skips_anchor_but_not_reference() -> None:
    name = next(iter(report_counts(_report())[1]))
    assert _check(anchor=_Anchor(None)) == []
    cand = _report()
    _empty_dimension(cand, name)
    got = _check(cand=cand, anchor=_Anchor(None))
    assert [t.detail["against"] for t in got if t.code == "dimension_emptiness"] == ["reference"]


def test_first_try_trips_only_the_offending_model() -> None:
    other = "other:model"
    trips = guard_first_try([_attempt(model=other), _attempt(attempts=3)])
    assert [(t.model, t.code) for t in trips] == [(MODEL, "retried")]


def test_second_model_in_the_same_run_is_checked_independently() -> None:
    other = "other:model"
    got = guard_completeness(
        weekly_set=[MODEL, other],
        candidate={MODEL: _report(), other: _report()},
        reference={MODEL: _report(), other: _report()},
        anchor=_Anchor(report_counts(_report())[1]),
        attempts=[_attempt(), _attempt(model=other, swap_growth_bytes=2 * GIB)],
        memory_reference={MODEL: 10 * GIB, other: 10 * GIB},
        ram_bytes=RAM,
        version=VERSION,
        cfg=CFG,
    )
    assert [(t.model, t.code) for t in got] == [(other, "swap_growth")]


def test_no_attempt_records_trips_no_peak() -> None:
    assert _codes(_check(attempts=[])) == ["no_peak"]


def test_no_reference_peak_and_over_ceiling_trip_together() -> None:
    got = _check(attempts=[_attempt(peak_footprint_bytes=86 * GIB)], memory_reference={})
    assert _codes(got) == ["memory_over_ceiling", "no_reference_peak"]


def test_trip_details_hold_only_typed_values() -> None:
    cand = _report()
    cand.suite_version = "free text from a report"
    cand.think_modes = ["off", "on"]
    task = cand.dimensions[0].tasks[0]
    task.stats = dataclasses.replace(task.stats, n=7)
    by_code = {t.code: t.detail for t in _check(cand=cand)}
    assert by_code["suite_version"] == {}
    assert by_code["think_modes"] == {"extra_modes": 1}
    assert by_code["draws_per_task"] == {"tasks": 1}
