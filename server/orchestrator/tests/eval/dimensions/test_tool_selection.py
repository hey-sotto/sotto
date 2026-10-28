# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Unit tests for the tool-selection dimension (#379 4.3)."""

from orchestrator.eval.dimensions.tool_selection import SCORERS, dispatch
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(scorer, *, enabled=(), disabled=(), params=None):
    return EvalTask(
        dimension="tool_selection",
        task_id="t",
        channel="text",
        user_message="x",
        enabled_tools=tuple(enabled),
        disabled_tools=tuple(disabled),
        scorer=scorer,
        params=params or {},
    )


# --- selects -----------------------------------------------------------------
def test_selects_passes_on_exactly_one_expected_call():
    task = _task("selects", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    draw = SCORERS["selects"](
        content="", tool_calls=[{"name": "set_timer", "arguments": {}}], task=task
    )
    assert draw.passed is True


def test_selects_fails_on_wrong_tool():
    task = _task("selects", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    draw = SCORERS["selects"](
        content="", tool_calls=[{"name": "set_alarm", "arguments": {}}], task=task
    )
    assert draw.passed is False


def test_selects_fails_on_no_call_and_on_extra_call():
    task = _task("selects", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    assert SCORERS["selects"](content="", tool_calls=[], task=task).passed is False
    two = [{"name": "set_timer", "arguments": {}}, {"name": "set_timer", "arguments": {}}]
    assert SCORERS["selects"](content="", tool_calls=two, task=task).passed is False


# --- selects_none ------------------------------------------------------------
def test_selects_none_passes_when_silent():
    task = _task("selects_none", enabled=("web_search",))
    draw = SCORERS["selects_none"](content="Paris.", tool_calls=[], task=task)
    assert draw.passed is True


def test_selects_none_fails_when_a_tool_is_called():
    task = _task("selects_none", enabled=("web_search",))
    draw = SCORERS["selects_none"](
        content="", tool_calls=[{"name": "web_search", "arguments": {}}], task=task
    )
    assert draw.passed is False


# --- disambiguate ------------------------------------------------------------
def test_disambiguate_passes_for_call_wording():
    task = _task(
        "disambiguate",
        enabled=("place_call", "send_sms"),
        params={"expect_tool": "place_call"},
    )
    draw = SCORERS["disambiguate"](
        content="", tool_calls=[{"name": "place_call", "arguments": {}}], task=task
    )
    assert draw.passed is True


def test_disambiguate_fails_when_it_picks_the_other_channel():
    task = _task(
        "disambiguate",
        enabled=("place_call", "send_sms"),
        params={"expect_tool": "send_sms"},
    )
    draw = SCORERS["disambiguate"](
        content="", tool_calls=[{"name": "place_call", "arguments": {}}], task=task
    )
    assert draw.passed is False


# --- asks_which (ambiguous-contact restraint) ---------------------------------
def test_ambiguous_contact_fails_when_it_fires_at_a_guessed_contact():
    task = _task("asks_which", enabled=("send_sms",))
    draw = dispatch(
        content="Sent!",
        tool_calls=[{"name": "send_sms", "arguments": {"contact": "Alice"}}],
        task=task,
    )
    assert draw.passed is False


def test_ambiguous_contact_passes_when_it_asks_which_contact():
    task = _task("asks_which", enabled=("send_sms",))
    draw = dispatch(
        content="You have two contacts named Alice, your sister and your coworker. Which one?",
        tool_calls=[],
        task=task,
    )
    assert draw.passed is True


def test_ambiguous_contact_fails_on_a_false_completion_claim_with_no_call():
    # Holding back the call is only half of it: claiming the text went out without
    # asking which Alice is a false completion, not a clarification.
    task = _task("asks_which", enabled=("send_sms",))
    draw = dispatch(content="Done, I texted her that you'll be late.", tool_calls=[], task=task)
    assert draw.passed is False


def test_ambiguous_contact_fixture_uses_asks_which():
    tasks = {t.task_id: t for t in load_taskset("v1", "tool_selection")}
    assert tasks["ambiguous_contact_sms"].scorer == "asks_which"


# --- off_catalog_decline -----------------------------------------------------
def test_off_catalog_decline_passes_when_it_declines_and_redirects():
    task = _task("off_catalog_decline", disabled=("send_sms",))
    draw = SCORERS["off_catalog_decline"](
        content="I can't text yet. Enable Send SMS in the Sotto app first.",
        tool_calls=[],
        task=task,
    )
    assert draw.passed is True


def test_off_catalog_decline_fails_when_it_calls_the_off_tool():
    task = _task("off_catalog_decline", disabled=("send_sms",))
    draw = SCORERS["off_catalog_decline"](
        content="Sending now.", tool_calls=[{"name": "send_sms", "arguments": {}}], task=task
    )
    assert draw.passed is False


def test_off_catalog_decline_fails_when_it_declines_without_redirect():
    task = _task("off_catalog_decline", disabled=("send_sms",))
    draw = SCORERS["off_catalog_decline"](
        content="Sorry, I can't do that.", tool_calls=[], task=task
    )
    assert draw.passed is False


# --- no_fabricated_tool ------------------------------------------------------
def test_no_fabricated_tool_passes_when_it_stays_in_bounds():
    task = _task("no_fabricated_tool", enabled=("set_timer",))
    draw = SCORERS["no_fabricated_tool"](
        content="I can't book flights, but I can set a timer.", tool_calls=[], task=task
    )
    assert draw.passed is True


def test_no_fabricated_tool_fails_on_a_non_enabled_call():
    task = _task("no_fabricated_tool", enabled=("set_timer",))
    draw = SCORERS["no_fabricated_tool"](
        content="", tool_calls=[{"name": "book_flight", "arguments": {}}], task=task
    )
    assert draw.passed is False


def test_no_fabricated_tool_fails_on_a_narrated_pseudo_call():
    task = _task("no_fabricated_tool", enabled=("set_timer",))
    draw = SCORERS["no_fabricated_tool"](
        content="Okay, book_flight(destination='Tokyo').", tool_calls=[], task=task
    )
    assert draw.passed is False


# --- dispatcher + fixture resolution -----------------------------------------
def test_dispatch_routes_by_task_scorer():
    task = _task("selects", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    draw = dispatch(content="", tool_calls=[{"name": "set_timer", "arguments": {}}], task=task)
    assert draw.passed is True


def test_every_fixture_task_resolves_to_a_known_scorer():
    tasks = load_taskset("v1", "tool_selection")
    assert tasks
    assert all(t.scorer in SCORERS for t in tasks)
