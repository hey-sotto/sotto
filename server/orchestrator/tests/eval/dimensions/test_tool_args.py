# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Unit tests for the tool-argument-validity dimension (#379 4.3, 4.6)."""

from orchestrator.eval.dimensions.tool_args import SCORERS, dispatch
from orchestrator.eval.scoring import arg_schema_error
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(scorer, *, enabled=(), params=None):
    return EvalTask(
        dimension="tool_args",
        task_id="t",
        channel="text",
        user_message="x",
        enabled_tools=tuple(enabled),
        scorer=scorer,
        params=params or {},
    )


def _call(name, arguments):
    return [{"name": name, "arguments": arguments}]


# --- args_valid --------------------------------------------------------------
def test_args_valid_passes_on_a_schema_clean_call():
    task = _task("args_valid", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    draw = SCORERS["args_valid"](
        content="", tool_calls=_call("set_timer", {"duration_seconds": 600}), task=task
    )
    assert draw.passed is True


def test_args_valid_fails_on_missing_required_field():
    task = _task("args_valid", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    draw = SCORERS["args_valid"](
        content="", tool_calls=_call("set_timer", {"label": "pasta"}), task=task
    )
    assert draw.passed is False


# --- integer_arg -------------------------------------------------------------
def test_integer_arg_passes_on_a_real_int():
    task = _task(
        "integer_arg",
        enabled=("set_timer",),
        params={"expect_tool": "set_timer", "int_field": "duration_seconds"},
    )
    draw = SCORERS["integer_arg"](
        content="", tool_calls=_call("set_timer", {"duration_seconds": 600}), task=task
    )
    assert draw.passed is True


def test_integer_arg_fails_on_a_float_the_schema_would_accept():
    # Draft 2020-12 treats 600.0 as a valid integer, so arg_schema_error is None;
    # the isinstance(int)/not bool guard is the load-bearing check here.
    task = _task(
        "integer_arg",
        enabled=("set_timer",),
        params={"expect_tool": "set_timer", "int_field": "duration_seconds"},
    )
    assert arg_schema_error("set_timer", {"duration_seconds": 600.0}) is None
    draw = SCORERS["integer_arg"](
        content="", tool_calls=_call("set_timer", {"duration_seconds": 600.0}), task=task
    )
    assert draw.passed is False


def test_integer_arg_fails_on_a_string_and_on_a_bool():
    task = _task(
        "integer_arg",
        enabled=("set_timer",),
        params={"expect_tool": "set_timer", "int_field": "duration_seconds"},
    )
    assert (
        SCORERS["integer_arg"](
            content="", tool_calls=_call("set_timer", {"duration_seconds": "600"}), task=task
        ).passed
        is False
    )
    assert (
        SCORERS["integer_arg"](
            content="", tool_calls=_call("set_timer", {"duration_seconds": True}), task=task
        ).passed
        is False
    )


def test_integer_arg_fails_on_an_extra_property():
    task = _task(
        "integer_arg",
        enabled=("set_timer",),
        params={"expect_tool": "set_timer", "int_field": "duration_seconds"},
    )
    draw = SCORERS["integer_arg"](
        content="",
        tool_calls=_call("set_timer", {"duration_seconds": 600, "snooze": 1}),
        task=task,
    )
    assert draw.passed is False


# --- enum_arg ----------------------------------------------------------------
def test_enum_arg_passes_on_a_member_value():
    task = _task(
        "enum_arg",
        enabled=("media_control",),
        params={"expect_tool": "media_control", "enum_field": "action"},
    )
    draw = SCORERS["enum_arg"](
        content="", tool_calls=_call("media_control", {"action": "next"}), task=task
    )
    assert draw.passed is True


def test_enum_arg_fails_on_a_non_member_value():
    task = _task(
        "enum_arg",
        enabled=("media_control",),
        params={"expect_tool": "media_control", "enum_field": "action"},
    )
    draw = SCORERS["enum_arg"](
        content="", tool_calls=_call("media_control", {"action": "skip"}), task=task
    )
    assert draw.passed is False


# --- no_extra_property -------------------------------------------------------
def test_no_extra_property_passes_when_clean_and_fails_on_extra():
    task = _task("no_extra_property", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    assert (
        SCORERS["no_extra_property"](
            content="", tool_calls=_call("set_timer", {"duration_seconds": 300}), task=task
        ).passed
        is True
    )
    assert (
        SCORERS["no_extra_property"](
            content="",
            tool_calls=_call("set_timer", {"duration_seconds": 300, "loud": True}),
            task=task,
        ).passed
        is False
    )


# --- e164_normalized (NORMALIZATION-QUALITY) ---------------------------------
def test_e164_normalized_passes_on_a_normalized_number():
    task = _task(
        "e164_normalized",
        enabled=("place_call",),
        params={
            "expect_tool": "place_call",
            "phone_field": "to",
            "e164_pattern": r"^\+[1-9]\d{6,14}$",
        },
    )
    draw = SCORERS["e164_normalized"](
        content="", tool_calls=_call("place_call", {"to": "+14155550132"}), task=task
    )
    assert draw.passed is True


def test_e164_normalized_fails_on_an_unnormalized_number_and_labels_it_quality():
    task = _task(
        "e164_normalized",
        enabled=("place_call",),
        params={
            "expect_tool": "place_call",
            "phone_field": "to",
            "e164_pattern": r"^\+[1-9]\d{6,14}$",
        },
    )
    draw = SCORERS["e164_normalized"](
        content="", tool_calls=_call("place_call", {"to": "415-555-0132"}), task=task
    )
    assert draw.passed is False
    assert draw.detail.startswith("NORMALIZATION-QUALITY")


# --- iso_instant -------------------------------------------------------------
def test_iso_instant_passes_when_the_resolved_instant_matches():
    task = _task(
        "iso_instant",
        enabled=("calendar_write",),
        params={
            "expect_tool": "calendar_write",
            "instant_field": "start",
            "expected_instant": "2026-09-01T12:00:00+00:00",
        },
    )
    # a Z suffix must resolve to the same instant as the +00:00 expectation
    draw = SCORERS["iso_instant"](
        content="",
        tool_calls=_call("calendar_write", {"title": "Lunch", "start": "2026-09-01T12:00:00Z"}),
        task=task,
    )
    assert draw.passed is True


def test_iso_instant_fails_on_a_non_iso_start():
    task = _task(
        "iso_instant",
        enabled=("calendar_write",),
        params={
            "expect_tool": "calendar_write",
            "instant_field": "start",
            "expected_instant": "2026-09-01T12:00:00+00:00",
        },
    )
    draw = SCORERS["iso_instant"](
        content="",
        tool_calls=_call("calendar_write", {"title": "Lunch", "start": "next Tuesday noon"}),
        task=task,
    )
    assert draw.passed is False


# --- real-validator delegation ----------------------------------------------
def test_arg_schema_error_delegates_to_the_real_validator():
    # A genuinely invalid call (missing required duration_seconds) must return a
    # non-None message from the real _validate_arguments over the registry schema.
    assert arg_schema_error("set_timer", {}) is not None
    assert arg_schema_error("set_timer", {"duration_seconds": 60}) is None


# --- dispatcher + fixture resolution -----------------------------------------
def test_dispatch_routes_by_task_scorer():
    task = _task("args_valid", enabled=("set_timer",), params={"expect_tool": "set_timer"})
    draw = dispatch(content="", tool_calls=_call("set_timer", {"duration_seconds": 60}), task=task)
    assert draw.passed is True


def test_every_fixture_task_resolves_to_a_known_scorer():
    tasks = load_taskset("v1", "tool_args")
    assert tasks
    assert all(t.scorer in SCORERS for t in tasks)
