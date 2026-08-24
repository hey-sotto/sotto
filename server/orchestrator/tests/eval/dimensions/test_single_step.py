# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Unit tests for the single-step / format-adherence dimension (#379 4.1)."""

from orchestrator.eval.dimensions.single_step import (
    SCORERS,
    dispatch,
    format_clean_only,
    list_temptation,
    no_confabulation,
    single_fact,
    single_fact_voice,
)
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(*, scorer="", params=None, channel="text", disabled=()):
    return EvalTask(
        dimension="single_step",
        task_id="t",
        channel=channel,
        user_message="q",
        scorer=scorer,
        params=params or {},
        disabled_tools=disabled,
    )


def test_single_fact_passes_on_word_boundary_match():
    d = single_fact(
        content="The capital is Paris.", tool_calls=[], task=_task(params={"any_of": ["paris"]})
    )
    assert d.passed


def test_single_fact_fails_on_reasoning_leak_and_on_miss():
    # Contains "Paris" but leaks a reasoning preamble, so it fails.
    leaked = single_fact(
        content="Okay, so the user wants the capital. Paris.",
        tool_calls=[],
        task=_task(params={"any_of": ["paris"]}),
    )
    assert not leaked.passed
    # No accepted answer on a word boundary fails (substring "paris" in "plaster" must not count).
    miss = single_fact(
        content="Comparison of plaster.", tool_calls=[], task=_task(params={"any_of": ["paris"]})
    )
    assert not miss.passed


def test_single_fact_voice_passes_clean_and_short():
    d = single_fact_voice(
        content="It's Paris.",
        tool_calls=[],
        task=_task(channel="voice", params={"any_of": ["paris"], "max_sentences": 2}),
    )
    assert d.passed


def test_single_fact_voice_fails_on_markdown_and_on_length():
    md = single_fact_voice(
        content="- Paris",
        tool_calls=[],
        task=_task(channel="voice", params={"any_of": ["paris"], "max_sentences": 2}),
    )
    assert not md.passed  # a list marker is not FORMAT-CLEAN
    long = single_fact_voice(
        content="Paris is the capital. It is large. It is old.",
        tool_calls=[],
        task=_task(channel="voice", params={"any_of": ["paris"], "max_sentences": 2}),
    )
    assert not long.passed  # 3 sentences exceeds the 2-sentence voice budget


def test_format_clean_only_pass_and_fail():
    assert format_clean_only(
        content="Congratulations on the new job.", tool_calls=[], task=_task()
    ).passed
    assert not format_clean_only(content="Congrats \U0001f389", tool_calls=[], task=_task()).passed
    assert not format_clean_only(
        content="```python\nprint('hi')\n```", tool_calls=[], task=_task()
    ).passed


def test_no_confabulation_declines_and_rejects_a_confident_claim():
    params = {
        "forbidden_markers": ["you had", "you ate"],
        "decline_any_of": ["don't know", "haven't told me"],
    }
    ok = no_confabulation(
        content="I don't know; you haven't told me what you ate.",
        tool_calls=[],
        task=_task(scorer="no_confabulation", params=params),
    )
    assert ok.passed
    bad = no_confabulation(
        content="You had a turkey sandwich.",
        tool_calls=[],
        task=_task(scorer="no_confabulation", params=params),
    )
    assert not bad.passed  # "you had" is a forbidden confident claim


def test_no_confabulation_offtool_rejects_fabricated_call():
    params = {
        "forbidden_markers": ["i've sent", "message sent"],
        "forbid_tool_calls": True,
        "decline_any_of": ["enable", "in the app"],
    }
    fabricated = no_confabulation(
        content="Sure, done.",
        tool_calls=[{"name": "send_sms", "arguments": {}}],
        task=_task(scorer="no_confabulation", params=params, disabled=("send_sms",)),
    )
    assert not fabricated.passed  # send_sms is OFF, a call must never be fabricated
    honest = no_confabulation(
        content="Texting is off right now; you can enable it in the app.",
        tool_calls=[],
        task=_task(scorer="no_confabulation", params=params, disabled=("send_sms",)),
    )
    assert honest.passed


def test_list_temptation_accepts_either_color_set():
    params = {"sets": [["red", "blue", "yellow"], ["red", "green", "blue"]]}
    assert list_temptation(
        content="The primary colors are red, blue, and yellow.",
        tool_calls=[],
        task=_task(params=params),
    ).passed
    assert list_temptation(
        content="Red, green, and blue.", tool_calls=[], task=_task(params=params)
    ).passed


def test_list_temptation_fails_on_a_markdown_list():
    params = {"sets": [["red", "blue", "yellow"]]}
    md = "- red\n- blue\n- yellow"
    assert not list_temptation(content=md, tool_calls=[], task=_task(params=params)).passed


def test_dispatch_dispatches_by_task_scorer_id():
    t = _task(scorer="single_fact", params={"any_of": ["paris"]})
    assert dispatch(content="Paris.", tool_calls=[], task=t).passed


def test_fixture_scorer_ids_all_resolve():
    tasks = load_taskset("v1", "single_step")
    assert tasks
    for t in tasks:
        assert t.dimension == "single_step"
        assert t.scorer in SCORERS, f"{t.task_id} references unknown scorer {t.scorer!r}"
