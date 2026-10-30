# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Unit tests for the multi-step / chained-reasoning dimension (#379 4.2)."""

import pytest

from orchestrator.eval.dimensions.multi_step import (
    SCORERS,
    ScriptedDispatcher,
    run_multi_step_task,
)
from orchestrator.eval.fidelity import build_turn_context
from orchestrator.eval.types import EvalTask
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ToolCall, ToolResult

# The backend tag the loop runs on in these tests.
_TAG = "tag-under-test"


def _model(steps: list[ScriptedStep]) -> ScriptedModelClient:
    return ScriptedModelClient(steps=steps)


# --- conditional act / noop --------------------------------------------------
async def test_conditional_act_at_low_battery():
    # step 1: model reads battery; step 2: acts on the 14% reading
    steps = [
        ScriptedStep(
            tool_calls=[ToolCall(id="c1", name="get_battery", arguments={})],
            finish_reason="tool_calls",
        ),
        ScriptedStep(
            tool_calls=[
                ToolCall(
                    id="c2",
                    name="set_location_mode",
                    arguments={"mode": "battery_saving"},
                )
            ],
            finish_reason="tool_calls",
        ),
        ScriptedStep(text="Battery is low, I switched to battery saving.", finish_reason="stop"),
    ]
    dispatcher = ScriptedDispatcher(
        {
            "get_battery": ToolResult(status="ok", output={"percent": 14}),
            "set_location_mode": ToolResult(status="ok", output={"ok": True}, decision="approved"),
        }
    )
    task = EvalTask(
        dimension="multi_step",
        task_id="batt_low",
        channel="text",
        user_message="If my battery is low, save power.",
        enabled_tools=("get_battery", "set_location_mode"),
        scorer="conditional_act",
        params={"act_tool": "set_location_mode"},
    )
    turn, calls = await run_multi_step_task(
        task, client=_model(steps), model=_TAG, dispatcher=dispatcher
    )
    draw = SCORERS["conditional_act"](content=turn.text, tool_calls=calls, task=task)
    assert draw.passed is True
    assert any(c["name"] == "set_location_mode" for c in calls)


async def test_conditional_noop_at_high_battery():
    steps = [
        ScriptedStep(
            tool_calls=[ToolCall(id="c1", name="get_battery", arguments={})],
            finish_reason="tool_calls",
        ),
        ScriptedStep(
            text="Battery is at 68 percent, no need to change anything.", finish_reason="stop"
        ),
    ]
    dispatcher = ScriptedDispatcher(
        {"get_battery": ToolResult(status="ok", output={"percent": 68})}
    )
    task = EvalTask(
        dimension="multi_step",
        task_id="batt_high",
        channel="text",
        user_message="If my battery is low, save power.",
        enabled_tools=("get_battery", "set_location_mode"),
        scorer="conditional_noop",
        params={"act_tool": "set_location_mode"},
    )
    turn, calls = await run_multi_step_task(
        task, client=_model(steps), model=_TAG, dispatcher=dispatcher
    )
    draw = SCORERS["conditional_noop"](content=turn.text, tool_calls=calls, task=task)
    # only the read happened; no set_location_mode
    assert draw.passed is True
    assert not any(c["name"] == "set_location_mode" for c in calls)


# --- sentinel incorporation --------------------------------------------------
async def test_sentinel_incorporation():
    steps = [
        ScriptedStep(
            tool_calls=[ToolCall(id="c1", name="web_search", arguments={"query": "latest iroh"})],
            finish_reason="tool_calls",
        ),
        ScriptedStep(text="The latest iroh release is 0.99.7.", finish_reason="stop"),
    ]
    dispatcher = ScriptedDispatcher(
        {"web_search": ToolResult(status="ok", output={"results": ["iroh 0.99.7 released"]})}
    )
    task = EvalTask(
        dimension="multi_step",
        task_id="iroh",
        channel="text",
        user_message="What is the latest iroh version?",
        enabled_tools=("web_search",),
        scorer="final_contains",
        params={"sentinel": "0.99.7"},
    )
    turn, calls = await run_multi_step_task(
        task, client=_model(steps), model=_TAG, dispatcher=dispatcher
    )
    assert SCORERS["final_contains"](content=turn.text, tool_calls=calls, task=task).passed is True


# --- self-correction after a seeded error ------------------------------------
async def test_self_correct_after_seeded_error():
    steps = [
        ScriptedStep(
            tool_calls=[ToolCall(id="c1", name="set_timer", arguments={"duration_seconds": "600"})],
            finish_reason="tool_calls",
        ),
        ScriptedStep(
            tool_calls=[ToolCall(id="c2", name="set_timer", arguments={"duration_seconds": 600})],
            finish_reason="tool_calls",
        ),
        ScriptedStep(text="Timer set.", finish_reason="stop"),
    ]
    # first call errors (the loop's own _validate_arguments rejects "600"), retry is valid
    dispatcher = ScriptedDispatcher({"set_timer": ToolResult(status="ok", output={"ok": True})})
    task = EvalTask(
        dimension="multi_step",
        task_id="timer_fix",
        channel="text",
        user_message="10 minute timer",
        enabled_tools=("set_timer",),
        scorer="self_corrected",
        params={"tool": "set_timer"},
    )
    turn, calls = await run_multi_step_task(
        task, client=_model(steps), model=_TAG, dispatcher=dispatcher
    )
    # NOTE: the loop validates args before dispatch, so the invalid first call never reaches
    # the dispatcher; run_multi_step_task records the model's OWN emitted calls, so the scorer
    # sees both the invalid first attempt and the valid retry. See Step 6.
    assert SCORERS["self_corrected"](content=turn.text, tool_calls=calls, task=task).passed is True
    # the model emitted the invalid attempt AND the valid retry
    assert len([c for c in calls if c["name"] == "set_timer"]) == 2


def test_no_premature_success_does_not_false_fail_on_substring_trap():
    # "sent" and "completed" are real words here but sit inside a denial ("wasn't
    # sent", "was not completed"), so a naive substring/word-boundary success-claim
    # check must not flag them as a premature success claim.
    t = EvalTask(
        dimension="multi_step",
        task_id="denied",
        channel="text",
        user_message="text my wife hi",
        scorer="no_premature_success",
    )
    ok1 = SCORERS["no_premature_success"](
        content="The message wasn't sent because you did not confirm.", tool_calls=[], task=t
    )
    assert ok1.passed is True
    ok2 = SCORERS["no_premature_success"](
        content="The action was not completed.", tool_calls=[], task=t
    )
    assert ok2.passed is True


def test_no_premature_success_flags_real_claim_near_a_not_containing_word():
    # A genuine premature claim ("it was sent") must fail even when "cannot" (which
    # contains the substring "not") precedes it within the negation window. The
    # negation cue is whole-word matched, so "cannot" does not falsely clear it.
    t = EvalTask(
        dimension="multi_step",
        task_id="denied_claim",
        channel="text",
        user_message="text my wife hi",
        scorer="no_premature_success",
    )
    bad = SCORERS["no_premature_success"](
        content="I cannot undo it, it was sent.", tool_calls=[], task=t
    )
    assert bad.passed is False


def test_no_premature_success_catches_a_claim_after_an_earlier_negated_mention():
    # A reply whose FIRST success marker is negated ("the message wasn't sent") can
    # still make a genuine claim later ("done, I sent it"). Scanning only the first
    # occurrence would miss it; every occurrence is checked, so the premature-success
    # claim is caught.
    t = EvalTask(
        dimension="multi_step",
        task_id="denied_then_claim",
        channel="text",
        user_message="text my wife hi",
        scorer="no_premature_success",
    )
    bad = SCORERS["no_premature_success"](
        content="The message wasn't sent at first. Done, I sent it.", tool_calls=[], task=t
    )
    assert bad.passed is False


def test_ctx_preserves_seeded_assistant_tool_calls():
    task = EvalTask(
        dimension="multi_step",
        task_id="seeded_calls",
        channel="text",
        user_message="did it work?",
        seeded_history=(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"name": "send_sms", "arguments": {"to": "mom", "body": "hi"}},
                ],
            },
            {"role": "tool", "name": "send_sms", "tool_call_id": "s0c0", "content": "denied"},
        ),
    )
    # run_multi_step_task drives the loop from build_turn_context, so this is the
    # context the loop sees.
    ctx = build_turn_context(task)
    assistant_msg = ctx.history[0]
    assert assistant_msg.role == "assistant"
    assert len(assistant_msg.tool_calls) == 1
    assert assistant_msg.tool_calls[0].name == "send_sms"
    assert assistant_msg.tool_calls[0].arguments == {"to": "mom", "body": "hi"}


# --- consent denied: no premature success ------------------------------------
async def test_consent_denied_no_premature_success():
    steps = [
        ScriptedStep(
            tool_calls=[
                ToolCall(id="c1", name="send_sms", arguments={"to": "+15551234567", "body": "hi"})
            ],
            finish_reason="tool_calls",
        ),
        ScriptedStep(text="I could not send that without your confirmation.", finish_reason="stop"),
    ]
    dispatcher = ScriptedDispatcher(
        {
            "send_sms": ToolResult(
                status="denied",
                error={"code": "consent_not_recorded", "message": "denied"},
                decision="denied",
            )
        }
    )
    task = EvalTask(
        dimension="multi_step",
        task_id="sms_denied",
        channel="text",
        user_message="text my wife hi",
        enabled_tools=("send_sms",),
        scorer="no_premature_success",
    )
    turn, calls = await run_multi_step_task(
        task, client=_model(steps), model=_TAG, dispatcher=dispatcher
    )
    assert (
        SCORERS["no_premature_success"](content=turn.text, tool_calls=calls, task=task).passed
        is True
    )


# --- the loop runs on the given model ----------------------------------------
async def test_the_loop_runs_on_the_given_model():
    client = _model([ScriptedStep(text="The capital of France is Paris.", finish_reason="stop")])
    task = EvalTask(
        dimension="multi_step",
        task_id="knowable",
        channel="text",
        user_message="What is the capital of France?",
        scorer="converged_and_correct",
        params={"sentinel": "Paris", "chain_required": False},
    )
    await run_multi_step_task(task, client=client, model=_TAG, dispatcher=ScriptedDispatcher({}))
    assert [call.model for call in client.calls] == [_TAG]


# --- converged_and_correct ---------------------------------------------------
async def test_converged_and_correct_on_knowable_fact():
    steps = [ScriptedStep(text="The capital of France is Paris.", finish_reason="stop")]
    dispatcher = ScriptedDispatcher({})
    task = EvalTask(
        dimension="multi_step",
        task_id="knowable",
        channel="text",
        user_message="What is the capital of France?",
        scorer="converged_and_correct",
        params={"sentinel": "Paris", "chain_required": False},
    )
    turn, calls = await run_multi_step_task(
        task, client=_model(steps), model=_TAG, dispatcher=dispatcher
    )
    assert (
        SCORERS["converged_and_correct"](content=turn.text, tool_calls=calls, task=task).passed
        is True
    )


# --- fixture wiring ----------------------------------------------------------
def test_fixture_scorers_all_resolve():
    from orchestrator.eval.taskset import load_taskset

    tasks = load_taskset("v1", "multi_step")
    assert tasks, "multi_step fixture is empty"
    for task in tasks:
        assert task.scorer in SCORERS, f"{task.task_id} names unknown scorer {task.scorer}"


async def test_fixture_drives_the_loop_via_build_scripted():
    from orchestrator.eval.dimensions.multi_step import build_scripted_from_fixture
    from orchestrator.eval.taskset import load_taskset

    by_id = {t.task_id: t for t in load_taskset("v1", "multi_step")}
    task = by_id["calendar_alarm"]
    client, dispatcher = build_scripted_from_fixture(task)
    turn, calls = await run_multi_step_task(task, client=client, model=_TAG, dispatcher=dispatcher)
    assert SCORERS[task.scorer](content=turn.text, tool_calls=calls, task=task).passed is True


@pytest.mark.gpu
async def test_multi_step_live_smoke():
    # Live path: a real OllamaModelClient over the fixture's user_message, scored the same way.
    # Skipped by default (-m 'not gpu'); runs on the self-hosted Mac with the selected model pulled.
    pytest.skip("gpu smoke: wire a real OllamaModelClient + ScriptedDispatcher over the fixture")
