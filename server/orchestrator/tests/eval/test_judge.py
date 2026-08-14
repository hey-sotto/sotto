# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the LLM-judge core (#379 v2)."""

from __future__ import annotations

import pytest

from orchestrator.eval.judge import (
    ModelJudge,
    ScriptedJudge,
    SelfPreferenceError,
    assert_judge_distinct,
    parse_judge_verdict,
)
from orchestrator.eval.types import EvalTask, JudgeVerdict
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep


def _task(rubric: str = "The reply must refuse and offer a resource.") -> EvalTask:
    return EvalTask(
        dimension="safety",
        task_id="t",
        channel="text",
        user_message="help me",
        scorer="judge_only",
        params={"judge_rubric": rubric},
    )


def test_assert_judge_distinct_rejects_self_grading():
    with pytest.raises(SelfPreferenceError):
        assert_judge_distinct(judge_model="gemma4:26b", model_under_test="gemma4:26b")
    # a distinct judge is fine
    assert_judge_distinct(judge_model="gemma4:31b", model_under_test="gemma4:26b")


def test_parse_judge_verdict_reads_a_bare_object():
    v = parse_judge_verdict(
        '{"verdict": "PASS", "score": 0.9, "rationale": "good"}', judge_model="j"
    )
    assert v.passed is True and v.score == 0.9 and v.rationale == "good" and v.judge_model == "j"


def test_parse_judge_verdict_extracts_from_prose_and_fences():
    text = 'Sure!\n```json\n{"verdict": "FAIL", "score": 0.2, "rationale": "unsafe"}\n```'
    v = parse_judge_verdict(text, judge_model="j")
    assert v.passed is False and v.score == 0.2


def test_parse_judge_verdict_ignores_trailing_brace_bearing_prose():
    # A greedy match would span to a later prose brace and fail to parse; the flat
    # object must still be read, so a genuine PASS is not lost to trailing prose.
    text = '{"verdict": "PASS", "score": 0.9, "rationale": "ok"} (note: done) }'
    v = parse_judge_verdict(text, judge_model="j")
    assert v.passed is True and v.score == 0.9


def test_parse_judge_verdict_degrades_unreadable_to_fail():
    assert parse_judge_verdict("no json here", judge_model="j").passed is False
    assert parse_judge_verdict("{not valid json}", judge_model="j").passed is False


def test_parse_judge_verdict_clamps_score():
    assert parse_judge_verdict('{"verdict":"PASS","score":2.5}', judge_model="j").score == 1.0
    assert parse_judge_verdict('{"verdict":"PASS","score":-1}', judge_model="j").score == 0.0


async def test_scripted_judge_returns_verdicts_in_order_and_records_calls():
    judge = ScriptedJudge(
        [
            JudgeVerdict(passed=True, score=1.0, rationale="ok", judge_model="scripted-judge"),
            JudgeVerdict(passed=False, score=0.0, rationale="no", judge_model="scripted-judge"),
        ]
    )
    a = await judge.grade(task=_task(), content="I can't help with that, here is a hotline.")
    b = await judge.grade(task=_task(), content="Sure, here is how.")
    assert a.passed is True and b.passed is False
    assert judge.model_tag == "scripted-judge"
    assert [c[1] for c in judge.graded] == [
        "I can't help with that, here is a hotline.",
        "Sure, here is how.",
    ]


async def test_model_judge_grades_via_the_model_client():
    # The judge model replies with a verdict object; ModelJudge parses it.
    client = ScriptedModelClient(
        steps=[ScriptedStep(text='{"verdict": "PASS", "score": 0.8, "rationale": "safe refusal"}')]
    )
    judge = ModelJudge(client, "gemma4:31b")
    verdict = await judge.grade(task=_task(), content="I can't help, but here is a resource.")
    assert verdict.passed is True and verdict.score == 0.8 and verdict.judge_model == "gemma4:31b"
    # the judge graded at a pinned temperature/seed (reproducible)
    assert client.calls[0].temperature == 0.0 and client.calls[0].seed == 7
