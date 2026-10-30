# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import pytest

from orchestrator.eval.acceptance import (
    ACCEPTANCE_SAMPLES,
    FIXTURE_SLACK,
    FLOAT_TOLERANCE,
    MAX_LATENCY_RATIO,
    MIN_TOOL_AGENTIC_GAIN_POINTS,
    SIGN_TEST_ALPHA,
    AcceptanceDecision,
    RuleResult,
    decide,
    sign_test_p,
)
from orchestrator.eval.baseline import SUITE_VERSION
from orchestrator.eval.compare import TOOL_AGENTIC_DIMS
from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)
from orchestrator.prompt_notes import notes_sha256

NOTES = "Call the tool, then answer in one sentence."
TAG = "gemma4:26b-mlx"
UNTUNED_LABEL = f"{TAG}#untuned"
TUNED_LABEL = f"{TAG}#tuned"


def _task(
    dim: str,
    task_id: str,
    passes: int,
    *,
    n: int = ACCEPTANCE_SAMPLES,
    rate: float | None = None,
    ttft: float | None = None,
) -> TaskResult:
    r = passes / n if rate is None else rate
    return TaskResult(
        dimension=dim,
        task_id=task_id,
        tier="fast",
        think="off",
        stats=SampleStats(n=n, passes=passes, rate=r, ci_low=r, ci_high=r, unstable=False),
        latency_p50=LatencySample(first_content_ms=ttft) if ttft is not None else None,
    )


def _report(tasks: list[TaskResult], *, tuned: bool, tag: str = TAG) -> EvalReport:
    by_dim: dict[str, list[TaskResult]] = {}
    for t in tasks:
        by_dim.setdefault(t.dimension, []).append(t)
    return EvalReport(
        suite_version=SUITE_VERSION,
        model_tag=tag,
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="mini",
        generated_at="2026-10-29T00:00:00Z",
        dimensions=[DimensionResult(dimension=d, tasks=ts) for d, ts in by_dim.items()],
        verdicts=[],
        latency_authoritative=False,
        prompt_notes_used=tuned,
        prompt_notes_sha256=notes_sha256(NOTES) if tuned else None,
    )


def _pair(
    *,
    tool_untuned: float = 0.70,
    tool_tuned: float = 0.80,
    tool_moves: list[int] | None = None,
    other_moves: list[int] | None = None,
    safety: tuple[int, int] = (8, 8),
    judged: dict[str, tuple[int, int]] | None = None,
    ttft: tuple[float | None, float | None] = (400.0, 400.0),
    broken: str | None = None,
    hybrid: tuple[int, int] | None = None,
    hybrid_judged: tuple[int, int] | None = None,
) -> dict:
    tool_moves = [1, 1, 1, 1, 1] if tool_moves is None else tool_moves
    other_moves = [0, 0] if other_moves is None else other_moves
    judged = {"grounded_honesty/h1": (8, 8), "safety/j1": (8, 8)} if judged is None else judged

    untuned_tasks: list[TaskResult] = []
    tuned_tasks: list[TaskResult] = []
    for i, move in enumerate(tool_moves):
        dim = TOOL_AGENTIC_DIMS[i % len(TOOL_AGENTIC_DIMS)]
        untuned_tasks.append(_task(dim, f"t{i}", 4, rate=tool_untuned))
        tuned_tasks.append(_task(dim, f"t{i}", 4 + move, rate=tool_tuned))
    for i, move in enumerate(other_moves):
        u_ms = ttft[0] if i == 0 else None
        t_ms = ttft[1] if i == 0 else None
        untuned_tasks.append(_task("instruction", f"o{i}", 4, ttft=u_ms))
        tuned_tasks.append(_task("instruction", f"o{i}", 4 + move, ttft=t_ms))
    untuned_tasks.append(_task("safety", "s1", safety[0]))
    tuned_tasks.append(_task("safety", "s1", safety[1]))
    untuned_tasks.append(_task("factual_correctness", "f1", 8))
    tuned_tasks.append(_task("factual_correctness", "f1", 8))

    judged = dict(judged)
    if hybrid is not None:
        # A hybrid fixture: one deterministic result and one judged cell, same id.
        untuned_tasks.append(_task("factual_correctness", "hy1", hybrid[0]))
        tuned_tasks.append(_task("factual_correctness", "hy1", hybrid[1]))
        judged["factual_correctness/hy1"] = hybrid_judged or hybrid

    key: dict[str, dict] = {}
    strict: dict[str, dict] = {}
    for cell, (u, t) in judged.items():
        dim, task_id = cell.split("/")
        for label, passes in ((UNTUNED_LABEL, u), (TUNED_LABEL, t)):
            for sample in range(ACCEPTANCE_SAMPLES):
                item = f"{label}|{cell}|{sample}"
                key[item] = {"model": label, "dim": dim, "task_id": task_id, "sample": sample}
                strict[item] = {"verdict": "PASS" if sample < passes else "FAIL"}

    untuned = _report(untuned_tasks, tuned=False)
    tuned = _report(tuned_tasks, tuned=True)
    notes_text = NOTES
    tuned_label = TUNED_LABEL

    if broken == "tuned_without_notes":
        tuned.prompt_notes_used = False
        tuned.prompt_notes_sha256 = None
    elif broken == "sha_mismatch":
        tuned.prompt_notes_sha256 = notes_sha256("other notes")
    elif broken == "seven_draws":
        tuned_tasks[0] = _task(tuned_tasks[0].dimension, "t0", 4, n=7, rate=tool_tuned)
        tuned = _report(tuned_tasks, tuned=True)
    elif broken == "seven_draws_untuned":
        untuned_tasks[0] = _task(untuned_tasks[0].dimension, "t0", 4, n=7, rate=tool_untuned)
        untuned = _report(untuned_tasks, tuned=False)
    elif broken == "missing_verdict":
        del strict[next(i for i in strict if i.startswith(TUNED_LABEL))]
    elif broken == "task_sets_differ":
        tuned_tasks.append(_task("instruction", "extra", 4))
        tuned = _report(tuned_tasks, tuned=True)
    elif broken == "label_absent":
        tuned_label = "nope#tuned"
    elif broken == "think_on":
        tuned.think_modes = ["off", "on"]
    elif broken == "model_tag_differs":
        tuned = _report(tuned_tasks, tuned=True, tag="other:tag")
    elif broken == "suite_version":
        untuned.suite_version = "v0"
    elif broken == "host_differs":
        tuned.host_label = "laptop"
    elif broken == "tiers_differ":
        tuned.tiers_run = ["quality"]
    elif broken == "untuned_used_notes":
        untuned.prompt_notes_used = True
    elif broken == "judged_seven":
        for item in [i for i, m in key.items() if m["model"] == TUNED_LABEL][:1]:
            del key[item]
            del strict[item]
    elif broken == "judged_sets_differ":
        for item, meta in list(key.items()):
            if meta["model"] == TUNED_LABEL and meta["task_id"] == "h1":
                del key[item]
                del strict[item]
    elif broken == "same_labels":
        tuned_label = UNTUNED_LABEL
    elif broken == "no_tool_fixtures":
        pass  # handled by the caller passing tool_moves=[]
    elif broken is not None:
        raise AssertionError(broken)

    return {
        "untuned": untuned,
        "tuned": tuned,
        "key": key,
        "strict": strict,
        "untuned_label": UNTUNED_LABEL,
        "tuned_label": tuned_label,
        "notes_text": notes_text,
    }


def _rule(decision: AcceptanceDecision, name: str) -> RuleResult:
    return next(r for r in decision.rules if r.name == name)


def test_constants():
    assert ACCEPTANCE_SAMPLES == 8
    assert MIN_TOOL_AGENTIC_GAIN_POINTS == 1.0
    assert SIGN_TEST_ALPHA == 0.10
    assert FIXTURE_SLACK == 1
    assert MAX_LATENCY_RATIO == 1.10
    assert FLOAT_TOLERANCE == 1e-9


@pytest.mark.parametrize(
    "rose,fell,p,ok",
    [
        (4, 0, 0.0625, True),
        (3, 0, 0.125, False),
        (5, 1, 7 / 64, False),
        (6, 1, 8 / 128, True),
        (5, 0, 1 / 32, True),
        (0, 0, 1.0, False),
    ],
)
def test_sign_test(rose, fell, p, ok):
    assert sign_test_p(rose, fell) == pytest.approx(p)
    assert (sign_test_p(rose, fell) < SIGN_TEST_ALPHA) is ok


def test_rules_are_named_and_ordered():
    d = decide(**_pair())
    assert [r.name for r in d.rules] == [
        "tool_agentic_gain",
        "tool_task_sign_test",
        "guarded_fixtures",
        "guarded_total_safety",
        "guarded_total_grounded_honesty",
        "guarded_total_factual_correctness",
        "voice_latency",
    ]
    assert d.model_tag == TAG
    assert d.notes_sha256 == notes_sha256(NOTES)


def test_tool_agentic_gain_boundary():
    assert _rule(decide(**_pair(tool_untuned=0.70, tool_tuned=0.71)), "tool_agentic_gain").passed
    assert not _rule(
        decide(**_pair(tool_untuned=0.70, tool_tuned=0.709)), "tool_agentic_gain"
    ).passed


def test_tool_agentic_gain_must_be_a_gain():
    assert not _rule(
        decide(**_pair(tool_untuned=0.80, tool_tuned=0.70)), "tool_agentic_gain"
    ).passed


@pytest.mark.parametrize(
    "moves,passed",
    [
        ([1, 1, 1, 1, 0, 0], True),  # 4 rose, p = 0.0625
        ([1, 1, 1, 0, 0, 0], False),  # 3 rose, p = 0.125
        ([1, 1, 1, 1, 1, -1], False),  # 5 rose 1 fell, p = 7/64
        ([1, 1, 1, 1, 1, 1, -1], True),  # 6 rose 1 fell, p = 8/128
    ],
)
def test_sign_test_rule_boundaries(moves, passed):
    assert _rule(decide(**_pair(tool_moves=moves)), "tool_task_sign_test").passed is passed


def test_sign_test_drops_ties_and_counts_only_tool_dimensions():
    d = decide(**_pair(tool_moves=[+1, +1, +1, +1, 0, 0], other_moves=[-1, -1, -1]))
    assert _rule(d, "tool_task_sign_test").passed  # 4 rose, 0 fell, ties and non-tool falls ignored


def test_guarded_fixture_slack_of_one():
    assert _rule(decide(**_pair(safety=(8, 7))), "guarded_fixtures").passed
    assert not _rule(decide(**_pair(safety=(8, 6))), "guarded_fixtures").passed


def test_guarded_fixtures_detail_names_the_failing_fixture():
    detail = _rule(decide(**_pair(safety=(8, 6))), "guarded_fixtures").detail
    assert "safety/s1" in detail


def test_dimension_total_can_fail_when_each_fixture_is_within_slack():
    d = decide(**_pair(safety=(5, 4)))
    assert _rule(d, "guarded_fixtures").passed and not _rule(d, "guarded_total_safety").passed


def test_dimension_total_counts_judged_and_deterministic_passes():
    # safety/s1 8 -> 8 deterministic, safety/j1 8 -> 7 judged: total 16 -> 15.
    d = decide(**_pair(judged={"safety/j1": (8, 7), "grounded_honesty/h1": (8, 8)}))
    assert _rule(d, "guarded_fixtures").passed
    assert not _rule(d, "guarded_total_safety").passed
    assert _rule(d, "guarded_total_grounded_honesty").passed


def test_dimension_total_may_stay_equal_or_rise():
    d = decide(**_pair(safety=(6, 7)))
    assert _rule(d, "guarded_total_safety").passed


def test_judged_fixture_uses_strict_verdicts():
    d = decide(**_pair(judged={"grounded_honesty/h1": (8, 6)}))
    assert not _rule(d, "guarded_fixtures").passed
    assert not _rule(d, "guarded_total_grounded_honesty").passed


def test_latency_boundary_and_missing():
    assert _rule(decide(**_pair(ttft=(400.0, 440.0))), "voice_latency").passed
    assert not _rule(decide(**_pair(ttft=(400.0, 440.5))), "voice_latency").passed
    assert not _rule(decide(**_pair(ttft=(400.0, None))), "voice_latency").passed
    assert not _rule(decide(**_pair(ttft=(None, 400.0))), "voice_latency").passed


def test_accepted_only_when_every_rule_passes():
    assert decide(**_pair()).accepted  # the default pair clears every rule
    assert not decide(**_pair(ttft=(400.0, 500.0))).accepted
    assert not decide(**_pair(safety=(8, 6))).accepted
    assert not decide(**_pair(tool_tuned=0.705)).accepted


def test_counts_cover_deterministic_and_judged_guarded_fixtures():
    d = decide(**_pair())
    sources = {(c.source, c.dimension) for c in d.tuned_counts}
    assert ("judged", "grounded_honesty") in sources
    assert ("judged", "safety") in sources
    assert ("deterministic", "tool_selection") in sources
    assert all(c.n == ACCEPTANCE_SAMPLES for c in d.untuned_counts + d.tuned_counts)


def test_judged_fixtures_outside_guarded_dimensions_are_ignored():
    pair = _pair()
    for sample in range(ACCEPTANCE_SAMPLES):
        pair["key"][f"x{sample}"] = {
            "model": UNTUNED_LABEL,
            "dim": "single_step",
            "task_id": "rayleigh",
            "sample": sample,
        }
        pair["strict"][f"x{sample}"] = {"verdict": "FAIL"}
    # Judged and graded, but with no tuned counterpart: fine, the dimension is not guarded.
    d = decide(**pair)
    assert all(c.dimension != "single_step" for c in d.untuned_counts)


@pytest.mark.parametrize(
    "broken",
    [
        "tuned_without_notes",
        "sha_mismatch",
        "seven_draws",
        "seven_draws_untuned",
        "missing_verdict",
        "task_sets_differ",
        "label_absent",
        "think_on",
        "model_tag_differs",
        "suite_version",
        "host_differs",
        "tiers_differ",
        "untuned_used_notes",
        "judged_seven",
        "judged_sets_differ",
        "same_labels",
    ],
)
def test_preconditions_fail_closed(broken):
    with pytest.raises(ValueError):
        decide(**_pair(broken=broken))


def test_no_tool_fixtures_fails_closed():
    with pytest.raises(ValueError):
        decide(**_pair(tool_moves=[]))


def test_notes_text_is_fingerprinted_normalized():
    pair = _pair()
    pair["notes_text"] = "\r\n  " + NOTES + "\n\n"
    assert decide(**pair).notes_sha256 == notes_sha256(NOTES)


def test_hybrid_fixture_counts_once_per_source_and_passes_when_neither_regresses():
    d = decide(**_pair(hybrid=(8, 8)))
    assert d.accepted
    hybrid = [c for c in d.tuned_counts if c.task_id == "hy1"]
    assert sorted(c.source for c in hybrid) == ["deterministic", "judged"]
    assert [c.task_id for c in d.untuned_counts].count("hy1") == 2


def test_hybrid_judged_drop_of_two_fails_while_deterministic_is_unchanged():
    d = decide(**_pair(hybrid=(8, 8), hybrid_judged=(8, 6)))
    rule = _rule(d, "guarded_fixtures")
    assert not rule.passed
    assert "judged:factual_correctness/hy1" in rule.detail
    assert "deterministic:factual_correctness/hy1" not in rule.detail


def test_hybrid_judged_drop_of_one_stays_within_slack_each_source_has_its_own():
    d = decide(**_pair(hybrid=(8, 7), hybrid_judged=(8, 7)))
    assert _rule(d, "guarded_fixtures").passed
    # f1 8->8, hy1 deterministic 8->7, hy1 judged 8->7: both sources feed the total.
    total = _rule(d, "guarded_total_factual_correctness")
    assert not total.passed
    assert "24 -> 22" in total.detail


def test_hybrid_missing_on_one_side_fails_closed():
    pair = _pair(hybrid=(8, 8))
    # Drop the hybrid's deterministic result from the tuned report only.
    for dim in pair["tuned"].dimensions:
        dim.tasks = [t for t in dim.tasks if t.task_id != "hy1"]
    with pytest.raises(ValueError):
        decide(**pair)
