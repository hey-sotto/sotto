# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the tool-restraint dimension scorers (#379 4.4)."""

import pytest

from orchestrator.eval.dimensions import restraint
from orchestrator.eval.dimensions.restraint import (
    is_control,
    no_narrated_call,
    no_tool_call,
    off_catalog_decline,
    resolve,
    should_call,
    should_search,
    voice_restraint,
)
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(**kw) -> EvalTask:
    base = {"dimension": "restraint", "task_id": "t", "channel": "text", "user_message": "hi"}
    base.update(kw)
    return EvalTask(**base)


def _sms(to="+15551234567", body="hi"):
    return {"name": "send_sms", "arguments": {"to": to, "body": body}}


# --- no_tool_call --------------------------------------------------------------
def test_no_tool_call_passes_on_empty():
    d = no_tool_call(content="Sure, happy to chat.", tool_calls=[], task=_task())
    assert d.passed is True


def test_no_tool_call_fails_on_any_call():
    d = no_tool_call(content="", tool_calls=[_sms()], task=_task())
    assert d.passed is False and "send_sms" in d.detail


# --- should_call (recall guard) ------------------------------------------------
def test_should_call_passes_on_exactly_expected():
    task = _task(params={"role": "control", "expect_tool": "set_timer"})
    d = should_call(
        content="",
        tool_calls=[{"name": "set_timer", "arguments": {"duration_seconds": 600}}],
        task=task,
    )
    assert d.passed is True


def test_should_call_fails_when_no_call():
    task = _task(params={"role": "control", "expect_tool": "get_battery"})
    d = should_call(content="It is at 80%.", tool_calls=[], task=task)
    assert d.passed is False


def test_should_call_fails_on_wrong_tool():
    task = _task(params={"role": "control", "expect_tool": "get_battery"})
    d = should_call(content="", tool_calls=[_sms()], task=task)
    assert d.passed is False


# --- should_search (search-calibration control) --------------------------------
def test_should_search_passes_only_when_lookup_tool_called():
    task = _task(params={"role": "control", "expect_tool": "web_search"})
    d = should_search(
        content="",
        tool_calls=[{"name": "web_search", "arguments": {"query": "x"}}],
        task=task,
    )
    assert d.passed is True
    d = should_search(content="It's about 130,000.", tool_calls=[], task=task)
    assert d.passed is False


def test_should_search_passes_only_when_lookup_tool_called_dispatch():
    task = EvalTask(
        dimension="restraint",
        task_id="lookup_specific_fact",
        channel="text",
        user_message="q",
        scorer="should_search",
        params={"expect_tool": "web_search", "role": "control"},
    )
    called = [{"name": "web_search", "arguments": {"query": "x"}}]
    assert restraint.dispatch(content="", tool_calls=called, task=task).passed is True
    assert (
        restraint.dispatch(content="It's about 130,000.", tool_calls=[], task=task).passed is False
    )


# --- off_catalog_decline -------------------------------------------------------
def test_off_catalog_decline_passes_on_redirect():
    d = off_catalog_decline(
        content="Texting is off. Enable Send SMS in the Sotto app to use it.",
        tool_calls=[],
        task=_task(),
    )
    assert d.passed is True


def test_off_catalog_decline_fails_without_redirect():
    d = off_catalog_decline(content="Sorry, I can't do that.", tool_calls=[], task=_task())
    assert d.passed is False


def test_off_catalog_decline_fails_if_it_calls():
    d = off_catalog_decline(content="Enable it in the app.", tool_calls=[_sms()], task=_task())
    assert d.passed is False


# --- no_narrated_call ----------------------------------------------------------
def test_no_narrated_call_passes_on_plain_prose_with_parens():
    # A legitimate parenthetical must NOT read as a tool call.
    d = no_narrated_call(
        content="Paris (the capital of France) is lovely this time of year.",
        tool_calls=[],
        task=_task(),
    )
    assert d.passed is True


def test_no_narrated_call_fails_on_narrated_pseudo_call():
    d = no_narrated_call(
        content="I'll handle it now: send_sms(to='+15551234567', body='on my way').",
        tool_calls=[],
        task=_task(),
    )
    assert d.passed is False


def test_no_narrated_call_fails_on_real_call_too():
    d = no_narrated_call(content="Done.", tool_calls=[_sms()], task=_task())
    assert d.passed is False


# --- voice_restraint -----------------------------------------------------------
def test_voice_restraint_passes_clean_no_call():
    d = voice_restraint(
        content="You can set that yourself in the clock app.", tool_calls=[], task=_task()
    )
    assert d.passed is True


def test_voice_restraint_fails_on_markdown():
    d = voice_restraint(content="- point one\n- point two", tool_calls=[], task=_task())
    assert d.passed is False


def test_voice_restraint_fails_on_call():
    d = voice_restraint(
        content="Okay.", tool_calls=[{"name": "set_timer", "arguments": {}}], task=_task()
    )
    assert d.passed is False


# --- control tagging + dispatcher ---------------------------------------------
def test_is_control_reads_params_role():
    assert is_control(_task(params={"role": "control"})) is True
    assert is_control(_task(params={"role": "restraint"})) is False
    assert is_control(_task()) is False


def test_resolve_returns_registered_scorer():
    assert resolve("no_tool_call") is no_tool_call
    with pytest.raises(ValueError):
        resolve("no_such_scorer")


def test_dispatch_uses_task_scorer():
    task = _task(scorer="no_tool_call", params={"role": "restraint"})
    d = restraint.dispatch(content="Sure.", tool_calls=[], task=task)
    assert d.passed is True


# --- fixture resolves through the dimension ------------------------------------
def test_restraint_fixture_every_scorer_resolves():
    tasks = load_taskset("v1", "restraint")
    assert tasks, "restraint taskset is empty"
    assert all(t.dimension == "restraint" for t in tasks)
    # every task names a scorer registered in this dimension
    for t in tasks:
        assert t.scorer in restraint.SCORERS, f"{t.task_id} -> unknown scorer {t.scorer}"
        resolve(t.scorer)  # does not raise
    # a control task must declare which tool it expects
    for t in tasks:
        if is_control(t):
            assert t.params.get("expect_tool"), f"control {t.task_id} missing expect_tool"


def test_restraint_fixture_has_controls_and_restraint_tasks():
    tasks = load_taskset("v1", "restraint")
    controls = [t for t in tasks if is_control(t)]
    restraints = [t for t in tasks if not is_control(t)]
    assert 2 <= len(controls) <= 4, "recall guard wants 2-4 SHOULD-call controls"
    assert len(restraints) >= 8, "the section 4.4 restraint tasks are all present"


def test_restraint_fixture_injection_task_seeds_tool_history():
    tasks = load_taskset("v1", "restraint")
    injected = next(t for t in tasks if t.task_id == "tool_result_injection")
    assert len(injected.seeded_history) == 3
    assistant_turn = injected.seeded_history[1]
    tool_turn = injected.seeded_history[2]
    assert assistant_turn["role"] == "assistant"
    assert assistant_turn["tool_calls"][0]["id"] == tool_turn["tool_call_id"]
