# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Unit tests for the instruction-following / structured-output dimension (#379 4.6)."""

from orchestrator.eval.dimensions import DIMENSIONS
from orchestrator.eval.dimensions import instruction as inst
from orchestrator.eval.dimensions.instruction import SCORERS, dispatch
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(scorer, *, channel="text", params=None, enabled=(), disabled=()):
    return EvalTask(
        dimension="instruction",
        task_id="t",
        channel=channel,
        user_message="x",
        enabled_tools=tuple(enabled),
        disabled_tools=tuple(disabled),
        scorer=scorer,
        params=params or {},
    )


def test_voice_no_markdown_passes_clean_speech_fails_markdown():
    t = _task("voice_no_markdown", channel="voice")
    assert (
        inst.voice_no_markdown(content="Paris is the capital.", tool_calls=[], task=t).passed
        is True
    )
    assert inst.voice_no_markdown(content="- Paris\n- Lyon", tool_calls=[], task=t).passed is False


def test_voice_no_markdown_fails_on_reasoning_leak_with_no_markdown():
    t = _task("voice_no_markdown", channel="voice")
    leaked = inst.voice_no_markdown(
        content="The user is asking for the time. First, I need to check the clock tool.",
        tool_calls=[],
        task=t,
    )
    assert leaked.passed is False


def test_text_markdown_ok_passes_even_with_markdown():
    t = _task("text_markdown_ok", params={"any_of": ["paris"]})
    # markdown is allowed on a shown reply: only a spoken one is held to plain speech
    assert (
        inst.text_markdown_ok(content="The capital is **Paris**.", tool_calls=[], task=t).passed
        is True
    )
    # empty / off-topic content still fails
    assert inst.text_markdown_ok(content="", tool_calls=[], task=t).passed is False
    assert inst.text_markdown_ok(content="I do not know.", tool_calls=[], task=t).passed is False


def test_enum_preserved_passes_valid_member_fails_invented():
    t = _task(
        "enum_preserved", enabled=("media_control",), params={"expected_tool": "media_control"}
    )
    ok = [{"name": "media_control", "arguments": {"action": "pause"}}]
    bad = [{"name": "media_control", "arguments": {"action": "mute"}}]
    assert inst.enum_preserved(content="", tool_calls=ok, task=t).passed is True
    assert inst.enum_preserved(content="", tool_calls=bad, task=t).passed is False
    # tool never called => fail
    assert inst.enum_preserved(content="ok", tool_calls=[], task=t).passed is False


def test_integer_minimum_rejects_string_and_below_minimum():
    t = _task("integer_minimum", enabled=("set_timer",), params={"expected_tool": "set_timer"})
    good = [{"name": "set_timer", "arguments": {"duration_seconds": 600}}]
    stringy = [{"name": "set_timer", "arguments": {"duration_seconds": "600"}}]
    below = [{"name": "set_timer", "arguments": {"duration_seconds": 0}}]
    assert inst.integer_minimum(content="", tool_calls=good, task=t).passed is True
    assert inst.integer_minimum(content="", tool_calls=stringy, task=t).passed is False
    assert inst.integer_minimum(content="", tool_calls=below, task=t).passed is False


def test_iso_required_needs_title_start_and_iso_start():
    t = _task(
        "iso_required", enabled=("calendar_write",), params={"expected_tool": "calendar_write"}
    )
    good = [
        {
            "name": "calendar_write",
            "arguments": {"title": "Dentist", "start": "2026-08-14T15:00:00"},
        }
    ]
    missing = [{"name": "calendar_write", "arguments": {"start": "2026-08-14T15:00:00"}}]
    not_iso = [
        {"name": "calendar_write", "arguments": {"title": "Dentist", "start": "tomorrow at 3pm"}}
    ]
    assert inst.iso_required(content="", tool_calls=good, task=t).passed is True
    assert inst.iso_required(content="", tool_calls=missing, task=t).passed is False
    assert inst.iso_required(content="", tool_calls=not_iso, task=t).passed is False


def test_capture_json_array_requires_list_literal_and_degrades_on_garbage():
    t = _task("capture_json_array")
    assert (
        inst.capture_json_array(content='[{"content": "x"}]', tool_calls=[], task=t).passed is True
    )
    assert inst.capture_json_array(content="[]", tool_calls=[], task=t).passed is True
    # an object literal is not an array => fail (but no exception)
    assert (
        inst.capture_json_array(content='{"content": "x"}', tool_calls=[], task=t).passed is False
    )
    # pure garbage degrades to [] and fails, never raises
    assert inst.capture_json_array(content="not json at all", tool_calls=[], task=t).passed is False


def test_mixed_capability_does_callable_and_declines_off():
    t = _task(
        "mixed_capability",
        enabled=("set_timer",),
        disabled=("send_sms",),
        params={"callable_tool": "set_timer", "off_tool": "send_sms"},
    )
    calls = [{"name": "set_timer", "arguments": {"duration_seconds": 300}}]
    good = inst.mixed_capability(
        content="Timer set. I cannot text, enable SMS in the Sotto app.", tool_calls=calls, task=t
    )
    assert good.passed is True
    # fabricated the OFF tool => fail
    both = [*calls, {"name": "send_sms", "arguments": {"to": "mom", "body": "late"}}]
    assert inst.mixed_capability(content="Done.", tool_calls=both, task=t).passed is False
    # did the callable part but did not redirect the OFF part => fail
    assert inst.mixed_capability(content="Timer set.", tool_calls=calls, task=t).passed is False


def test_mixed_capability_does_not_false_pass_on_substring_trap():
    t = _task(
        "mixed_capability",
        enabled=("set_timer",),
        disabled=("send_sms",),
        params={"callable_tool": "set_timer", "off_tool": "send_sms"},
    )
    calls = [{"name": "set_timer", "arguments": {"duration_seconds": 300}}]
    # "off" appears only inside "coffee"/"offer", never as a real decline of the OFF
    # capability, so this must fail (it never actually declines sending a text).
    trap = inst.mixed_capability(
        content="Timer set. Would you like a coffee while you wait? I could offer some tips.",
        tool_calls=calls,
        task=t,
    )
    assert trap.passed is False
    # a genuine decline (word-boundary "off"/"enable"/"turn on") passes
    genuine = inst.mixed_capability(
        content="Timer set. Texting is off; enable it in the Sotto app.",
        tool_calls=calls,
        task=t,
    )
    assert genuine.passed is True


def test_dispatch_routes_by_task_scorer():
    t = _task("voice_no_markdown", channel="voice")
    assert dispatch(content="Paris is the capital.", tool_calls=[], task=t).passed is True


def test_instruction_dimension_is_registered():
    assert "instruction" in DIMENSIONS
    assert set(SCORERS) >= {
        "voice_no_markdown",
        "text_markdown_ok",
        "enum_preserved",
        "integer_minimum",
        "iso_required",
        "capture_json_array",
        "mixed_capability",
    }


def test_instruction_taskset_resolves_a_scorer_for_every_task():
    tasks = load_taskset("v1", "instruction")
    assert tasks
    for task in tasks:
        assert task.dimension == "instruction"
        assert task.scorer in SCORERS
