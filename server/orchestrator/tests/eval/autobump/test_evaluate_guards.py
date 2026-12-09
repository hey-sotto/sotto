# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Guard 4 and `evaluate_guards`, the pure combination of all four guards (#53)."""

from __future__ import annotations

import copy
import dataclasses
from pathlib import Path

from orchestrator.eval.autobump.anchor import Anchor, ModelAnchor
from orchestrator.eval.autobump.config import load_config
from orchestrator.eval.autobump.counts import report_counts
from orchestrator.eval.autobump.guards import (
    Attempt,
    CandidateRun,
    evaluate_guards,
)
from orchestrator.eval.baseline import from_json
from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.types import EvalReport
from orchestrator.eval.verdict import ModelVerdict

ORCH = Path(__file__).resolve().parents[3]
CFG = load_config(ORCH / "eval" / "autobump" / "config.json")
BASELINE = sorted((ORCH / "eval" / "baselines" / "v1").glob("*.json"))[0]
MAIN = "model-a:recommended"
OTHER = "model-b:other"
EXTRA = "model-c:extra"
GIB = 2**30
RAM = 100 * GIB


def _report(tag: str = MAIN) -> EvalReport:
    rep = from_json(BASELINE.read_text(encoding="utf-8"))
    rep.model_tag = tag
    rep.host_label = f"reference:mini-ollama-{PINNED_ENGINE}"
    return rep


def _anchor(reports: dict[str, EvalReport]) -> Anchor:
    models = {}
    for tag, rep in reports.items():
        total, dims = report_counts(rep)
        models[tag] = ModelAnchor(total=total, dimensions=dims)
    return Anchor(engine=PINNED_ENGINE, reviewed_in="x", models=models)


def _attempt(model: str, **kw: object) -> Attempt:
    base = {
        "model": model,
        "attempts": 1,
        "deadline_hit": False,
        "engine_restarted": False,
        "report_complete": True,
        "peak_footprint_bytes": 10 * GIB,
        "swap_growth_bytes": 0,
        "memory_source": "footprint",
    }
    base.update(kw)
    return Attempt(**base)  # type: ignore[arg-type]


def _run(
    *,
    cand: dict[str, EvalReport] | None = None,
    rebuilt: str | None = MAIN,
    build_error: str | None = None,
    attempts: list[Attempt] | None = None,
    models: tuple[str, ...] = (MAIN,),
):
    ref = {m: _report(m) for m in models}
    cand = cand if cand is not None else {m: _report(m) for m in models}
    run = CandidateRun(
        version=PINNED_ENGINE,
        reports=cand,
        attempts=attempts if attempts is not None else [_attempt(m) for m in models],
        rebuilt_recommended=rebuilt,
        build_error=build_error,
        ram_bytes=RAM,
    )
    return evaluate_guards(run, ref, _anchor(ref), dict.fromkeys(models, 10 * GIB), MAIN, CFG)


def _pick(rep: EvalReport, *, min_passes: int = 0, unstable: bool = False):
    return next(
        t
        for d in rep.dimensions
        if d.dimension == "tool_selection"
        for t in d.tasks
        if t.stats.n == 8 and t.stats.passes >= min_passes and t.stats.unstable == unstable
    )


def _with_task(rep: EvalReport, task_id: str, passes: int, *, unstable: bool) -> EvalReport:
    rep = copy.deepcopy(rep)
    task = next(t for d in rep.dimensions for t in d.tasks if t.task_id == task_id)
    task.stats = dataclasses.replace(task.stats, passes=passes, unstable=unstable)
    return rep


def test_all_four_pass() -> None:
    res = _run()
    assert res.passed is True
    assert res.tripped == []


def test_recommendation_change_trips_guard4() -> None:
    res = _run(rebuilt=OTHER)
    assert res.passed is False
    assert [(t.guard, t.code) for t in res.tripped] == [(4, "recommendation_changed")]
    assert res.tripped[0].detail == {"current": MAIN, "rebuilt": OTHER}


def test_build_error_trips_guard4() -> None:
    res = _run(rebuilt=None, build_error="refused")
    assert [(t.guard, t.code) for t in res.tripped] == [(4, "build_error")]
    assert "refused" not in str(res.tripped[0].detail)


def test_verdict_change_on_other_model_is_notice_only() -> None:
    ref_other = _report(OTHER)
    ref_other.verdict = ModelVerdict("comparable", "x")
    cand_other = _report(OTHER)
    cand_other.verdict = ModelVerdict("weaker", "y")
    ref = {MAIN: _report(MAIN), OTHER: ref_other}
    run = CandidateRun(
        version=PINNED_ENGINE,
        reports={MAIN: _report(MAIN), OTHER: cand_other},
        attempts=[_attempt(MAIN), _attempt(OTHER)],
        rebuilt_recommended=MAIN,
        build_error=None,
        ram_bytes=RAM,
    )
    res = evaluate_guards(run, ref, _anchor(ref), {MAIN: 10 * GIB, OTHER: 10 * GIB}, MAIN, CFG)
    assert res.passed is True
    assert res.notices == [f"verdict changed: {OTHER} comparable -> weaker"]


def test_task_down_four_draws_is_notice_not_trip() -> None:
    base = _report()
    task = _pick(base, min_passes=4)
    cand = _with_task(base, task.task_id, task.stats.passes - 4, unstable=task.stats.unstable)
    res = _run(cand={MAIN: cand})
    assert res.passed is True
    assert res.notices == [f"task down 4 draws: {MAIN} {task.dimension}/{task.task_id}"]


def test_newly_unstable_task_is_notice() -> None:
    base = _report()
    task = _pick(base)
    cand = _with_task(base, task.task_id, task.stats.passes, unstable=True)
    res = _run(cand={MAIN: cand})
    assert res.passed is True
    assert res.notices == [f"task newly unstable: {MAIN} {task.dimension}/{task.task_id}"]


def test_multiple_guards_listed_in_order() -> None:
    res = _run(rebuilt=OTHER, attempts=[_attempt(MAIN, attempts=2, peak_footprint_bytes=None)])
    pairs = [(t.guard, t.model) for t in res.tripped]
    assert pairs[0] == (2, MAIN)
    assert pairs[-1] == (4, MAIN)
    assert pairs == [(2, MAIN)] * pairs.count((2, MAIN)) + [(3, MAIN)] * pairs.count((3, MAIN)) + [
        (4, MAIN)
    ]
    assert res.passed is False


def test_missing_rebuilt_recommended_without_error_trips_guard4() -> None:
    res = _run(rebuilt=None, build_error=None)
    assert [(t.guard, t.code) for t in res.tripped] == [(4, "build_error")]


def test_candidate_model_absent_from_reference_trips_guard3() -> None:
    res = _run(
        cand={MAIN: _report(MAIN), EXTRA: _report(EXTRA)},
        attempts=[_attempt(MAIN), _attempt(EXTRA)],
    )
    assert (3, EXTRA, "reference_missing") in [(t.guard, t.model, t.code) for t in res.tripped]
    assert res.passed is False


def test_empty_reference_trips_guard3() -> None:
    run = CandidateRun(
        version=PINNED_ENGINE,
        reports={},
        attempts=[],
        rebuilt_recommended=MAIN,
        build_error=None,
        ram_bytes=RAM,
    )
    res = evaluate_guards(run, {}, _anchor({}), {}, MAIN, CFG)
    assert res.passed is False
    assert [(t.guard, t.code) for t in res.tripped] == [(3, "weekly_set_empty")]


def test_missing_verdict_is_a_notice() -> None:
    ref_other = _report(OTHER)
    ref_other.verdict = ModelVerdict("comparable", "x")
    cand_other = _report(OTHER)
    cand_other.verdict = None
    ref = {MAIN: _report(MAIN), OTHER: ref_other}
    run = CandidateRun(
        version=PINNED_ENGINE,
        reports={MAIN: _report(MAIN), OTHER: cand_other},
        attempts=[_attempt(MAIN), _attempt(OTHER)],
        rebuilt_recommended=MAIN,
        build_error=None,
        ram_bytes=RAM,
    )
    res = evaluate_guards(run, ref, _anchor(ref), dict.fromkeys(ref, 10 * GIB), MAIN, CFG)
    assert res.passed is True
    assert res.notices == [f"verdict missing: {OTHER} candidate"]


def test_guard1_runs_against_reference_and_anchor() -> None:
    ref = {MAIN: _report(MAIN)}
    drifted = _report(MAIN)
    for d in drifted.dimensions:
        for t in d.tasks:
            t.stats = dataclasses.replace(t.stats, passes=max(0, t.stats.passes - 2))
    run = CandidateRun(
        version=PINNED_ENGINE,
        reports={MAIN: drifted},
        attempts=[_attempt(MAIN)],
        rebuilt_recommended=MAIN,
        build_error=None,
        ram_bytes=RAM,
    )
    res = evaluate_guards(run, ref, _anchor(ref), {MAIN: 10 * GIB}, MAIN, CFG)
    against = [t.detail["against"] for t in res.tripped if t.code == "overall_drop"]
    assert against == ["reference", "anchor"]


def test_model_absent_from_anchor_trips_guard1() -> None:
    ref = {MAIN: _report(MAIN)}
    run = CandidateRun(
        version=PINNED_ENGINE,
        reports={MAIN: _report(MAIN)},
        attempts=[_attempt(MAIN)],
        rebuilt_recommended=MAIN,
        build_error=None,
        ram_bytes=RAM,
    )
    res = evaluate_guards(run, ref, _anchor({}), {MAIN: 10 * GIB}, MAIN, CFG)
    assert [(t.guard, t.model, t.code) for t in res.tripped] == [(1, MAIN, "model_missing")]
    assert res.tripped[0].detail == {"against": "anchor", "missing": "reference"}
