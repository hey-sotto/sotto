# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.agent import VOICE_SYSTEM_PROMPT, PromptAssembler
from orchestrator.eval.fidelity import build_request, build_turn_context
from orchestrator.eval.types import EvalTask


def test_build_request_uses_voice_prompt_for_voice_channel():
    task = EvalTask(
        dimension="single_step", task_id="cap", channel="voice", user_message="capital of France?"
    )
    req = build_request(task, model="m")
    system = req.messages[0]
    assert system.role == "system"
    assert VOICE_SYSTEM_PROMPT.split(".")[0] in system.content


def test_build_request_serializes_enabled_tool_via_real_schema():
    task = EvalTask(
        dimension="tool",
        task_id="timer",
        channel="text",
        user_message="10 minute timer",
        enabled_tools=("set_timer",),
    )
    req = build_request(task, model="m")
    names = {t.name for t in req.tools}
    assert names == {"set_timer"}
    assert req.tools[0].parameters["additionalProperties"] is False


def test_build_request_folds_disabled_tool_into_off_catalog():
    task = EvalTask(
        dimension="tool",
        task_id="sms_off",
        channel="text",
        user_message="text my wife",
        disabled_tools=("send_sms",),
    )
    req = build_request(task, model="m")
    system = req.messages[0].content
    assert "## Tools that exist but are OFF" in system
    assert "disabled; tell the user to enable it in the SOTTO app" in system


def test_build_request_matches_prompt_assembler_byte_for_byte():
    task = EvalTask(
        dimension="single_step",
        task_id="mem",
        channel="text",
        user_message="what did I say?",
        memories=("iroh 0.99.7 is pinned",),
    )
    req = build_request(task, model="m")
    ctx = build_turn_context(task)
    expected_msgs, _ = PromptAssembler().build(ctx)
    assert req.messages[0].content == expected_msgs[0].content


def test_build_request_seeds_history_before_user_message():
    task = EvalTask(
        dimension="tool",
        task_id="inj",
        channel="text",
        user_message="do it",
        seeded_history=({"role": "assistant", "content": "ok"},),
    )
    req = build_request(task, model="m")
    roles = [m.role for m in req.messages]
    assert roles == ["system", "assistant", "user"]
