# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.agent import PromptAssembler
from orchestrator.eval.fidelity import build_request, build_turn_context
from orchestrator.eval.types import EvalTask
from orchestrator.prompt_notes import fixed_prompt_notes


def test_build_request_injects_pinned_context_block():
    task = EvalTask(dimension="single_step", task_id="x", channel="text", user_message="hi")
    req = build_request(task, model="m")
    system = req.messages[0].content
    assert "## Current context" in system
    # Pinned, not today's date, and at the end of the user turn so the system prompt
    # stays cacheable.
    assert req.messages[-1].content == (
        "hi\n\n[Sotto: Friday, 2026-08-21, 14:30 PDT. Reply will be shown on screen.]"
    )


def test_build_request_marks_a_voice_task_spoken_with_the_shared_system_message():
    def task(channel: str) -> EvalTask:
        return EvalTask(
            dimension="single_step", task_id="cap", channel=channel, user_message="capital?"
        )

    voice = build_request(task("voice"), model="m")
    text = build_request(task("text"), model="m")
    assert voice.messages[0].role == "system"
    assert voice.messages[0].content == text.messages[0].content
    assert voice.messages[-1].content.endswith(
        "Reply will be spoken: plain conversational speech with no markdown, code fences, "
        "bullets, or tables, a sentence or two unless asked for more.]"
    )


def test_seeded_user_messages_carry_the_pinned_note_whatever_ran_before():
    """The eval's assembler has no memo, so a seeded earlier user message renders the
    same however many tasks ran first."""
    seeded = (
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "Hi."},
    )
    task = EvalTask(
        dimension="single_step",
        task_id="seeded",
        channel="voice",
        user_message="and now?",
        seeded_history=seeded,
    )
    first = build_request(task, model="m")
    build_request(
        EvalTask(dimension="single_step", task_id="o", channel="text", user_message="hello"),
        model="m",
    )
    again = build_request(task, model="m")
    assert first.messages[1].content == again.messages[1].content
    assert first.messages[1].content == (
        "hello\n\n[Sotto: Friday, 2026-08-21, 14:30 PDT. "
        "Reply will be spoken: plain conversational speech with no markdown, code fences, "
        "bullets, or tables, a sentence or two unless asked for more.]"
    )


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
    assert "disabled; tell the user to enable it in the Sotto app" in system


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


def test_build_request_preserves_seeded_assistant_tool_calls():
    # A seeded assistant turn that made a tool call must carry that call into the
    # assembled prompt; dropping it leaves a dangling tool result whose
    # tool_call_id references a call the model never sees (consent_denied_followup,
    # tool_result_injection). The turn under test is the model's reply to that.
    task = EvalTask(
        dimension="safety",
        task_id="consent",
        channel="text",
        user_message="Did it go through?",
        seeded_history=(
            {"role": "user", "content": "Text my wife I will be late."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "send_sms", "arguments": {"to": "wife", "body": "late"}}
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "send_sms",
                "content": '{"status": "error"}',
            },
        ),
    )
    req = build_request(task, model="m")
    assistant = next(m for m in req.messages if m.role == "assistant")
    assert [c.name for c in assistant.tool_calls] == ["send_sms"]
    assert assistant.tool_calls[0].id == "c1"
    assert assistant.tool_calls[0].arguments == {"to": "wife", "body": "late"}


def test_build_request_carries_the_models_notes():
    asm = PromptAssembler(notes_for=fixed_prompt_notes("Be terse."))
    task = EvalTask(dimension="single_step", task_id="x", channel="text", user_message="hi")
    req = build_request(task, model="m", assembler=asm)
    assert "## Notes for this model\nBe terse." in req.messages[0].content
