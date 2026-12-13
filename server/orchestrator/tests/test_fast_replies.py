# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the Mac template replies (fast-path design sections 3 and 4).

The module is pure, so the screen and the vocabulary are tested directly. The loop
tests drive ``run_agent_turn`` with a scripted model and a recording dispatcher, and
count model requests: the template path must make exactly one, and every case that is
not a plain success must make two.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from orchestrator import fast_replies
from orchestrator.agent import run_agent_turn, run_agent_turn_buffered
from orchestrator.audit import InMemoryAuditLog
from orchestrator.chat_titles import is_title_request
from orchestrator.fast_replies import render_duration, screen_request, template_reply
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    ActivityUpdate,
    AssistantTextDelta,
    ModelMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnCompleted,
    TurnContext,
    Usage,
)
from orchestrator.store import InMemoryChatStore

_MODEL = "tag-x"


@pytest.mark.parametrize(
    ("text", "passes"),
    [
        ("Set a timer for five minutes.", True),
        ("Please set a timer for ten minutes thank you", True),
        ("Please set a timer for ten minutes, thank you", False),
        ("Can you please pause", True),
        ("could you pause the music for me", True),
        ("Set a timer for one hour and thirty minutes", True),
        ("Set a timer for an hour and a half", True),
        ("wake me up at 7:30", True),
        ("what's my battery", True),
        # Extra clauses and vetoed words decline.
        ("set a timer for ten minutes and then tell me what to cook", False),
        ("don't set a timer for five minutes", False),
        ("dont pause", False),
        ("cancel the timer", False),
        ("set a timer for five minutes or ten", False),
        ("text mom that I'm on my way", False),
        ("set an alarm for tomorrow at seven", False),
        # Review round 1, E1: a second sentence or clause hides in punctuation.
        ("set a timer for five minutes, turn on the flashlight", False),
        ("Set a 5 minute timer. Pause the music.", False),
        ("turn on the flashlight and a half hour timer", False),
        ("set a timer for five minutes; pause", False),
        ("pause! play", False),
        ("is it paused? pause", False),
        # Final punctuation, a decimal point and a clock colon are not sentence breaks.
        ("Pause.", True),
        ("Set a timer for five minutes!", True),
        ("set a timer for 2.5 minutes", True),
        ("wake me up at 7:30", True),
        ("set a timer for two and a half minutes", True),
        ("set a timer for an hour and a half", True),
        ("set a timer for one hour and a half", True),
        ("set a timer for ten and a half", False),
        # Re-review F2: "and a half" ends the request, so it cannot start a second timer.
        ("set a timer for five minutes and a half hour timer", False),
        # Review round 1, N1: other apostrophes and "cannot".
        ("don\u00b4t turn on the flashlight", False),
        ("don\u2018t pause", False),
        ("don`t pause", False),
        ("don\u02bct pause", False),
        ("cannot pause", False),
        ("pause it", True),  # the Mac stops at the screen; "it" is not vetoed
        ("pause because it is loud", False),
        # Length: more than 14 words left declines.
        (" ".join(["pause"] * 15), False),
        (" ".join(["pause"] * 14), True),
        ("", False),
    ],
)
def test_screen(text: str, passes: bool) -> None:
    assert screen_request(text) is passes


def test_screen_strips_only_one_prefix_and_one_suffix() -> None:
    # Two stacked prefixes: only the longest first one is removed, "please" remains
    # as a plain word, which is not vetoed, so the screen passes on length alone.
    assert screen_request("can you please please set a timer for five minutes") is True
    # A prefix hides nothing: the vetoed word after it still declines.
    assert screen_request("please set a timer and then call mom") is False


def test_screen_and_exception_only_in_duration_forms() -> None:
    assert screen_request("timer for one hour and thirty minutes") is True
    assert screen_request("timer for five minutes and thirty seconds") is True
    assert screen_request("timer for an hour and a half") is True
    assert screen_request("pause and play") is False
    assert screen_request("set a timer for five minutes and call mom") is False


def test_veto_list_shares_no_word_with_the_replies() -> None:
    reply_words = {
        word
        for reply in (
            "Timer set for one hour and thirty minutes.",
            "Alarm set for 7:30 AM.",
            "Battery is at 64 percent and charging.",
            "Flashlight on.",
            "Playing. Paused. Stopped. Next track. Previous track.",
        )
        for word in reply.lower().replace(".", "").replace(":", " ").split()
    }
    shared = (reply_words & fast_replies.VETO_WORDS) - {"and"}
    assert shared == set()


@pytest.mark.parametrize("seconds", [0, -5, 86_401])
def test_render_duration_rejects_out_of_range_input(seconds: int) -> None:
    with pytest.raises(ValueError):
        render_duration(seconds)


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (1, "one second"),
        (60, "one minute"),
        (300, "five minutes"),
        (5400, "one hour and thirty minutes"),
        (3661, "one hour, one minute and one second"),
        (90, "one minute and thirty seconds"),
        (86400, "twenty four hours"),
        (2700, "forty five minutes"),
    ],
)
def test_render_duration(seconds: int, words: str) -> None:
    assert render_duration(seconds) == words


def _ok(output: dict[str, object]) -> ToolResult:
    return ToolResult(status="ok", output=output)


@pytest.mark.parametrize(
    ("name", "arguments", "output", "reply"),
    [
        (
            "set_timer",
            {"duration_seconds": 300},
            {"timer_set": True, "duration_seconds": 300},
            "Timer set for five minutes.",
        ),
        (
            "set_alarm",
            {"time": "07:30"},
            {"alarm_set": True, "time": "07:30"},
            "Alarm set for 7:30 AM.",
        ),
        (
            "set_alarm",
            {"time": "00:05"},
            {"alarm_set": True, "time": "00:05"},
            "Alarm set for 12:05 AM.",
        ),
        (
            "set_alarm",
            {"time": "12:00"},
            {"alarm_set": True, "time": "12:00"},
            "Alarm set for 12:00 PM.",
        ),
        (
            "set_alarm",
            {"time": "19:45"},
            {"alarm_set": True, "time": "19:45"},
            "Alarm set for 7:45 PM.",
        ),
        ("get_battery", {}, {"level_percent": 64, "charging": False}, "Battery is at 64 percent."),
        (
            "get_battery",
            {},
            {"level_percent": 64, "charging": True},
            "Battery is at 64 percent and charging.",
        ),
        ("toggle_flashlight", {"on": True}, {"on": True}, "Flashlight on."),
        ("toggle_flashlight", {"on": False}, {"on": False}, "Flashlight off."),
        ("media_control", {"action": "play"}, {"action": "play", "dispatched": True}, "Playing."),
        ("media_control", {"action": "pause"}, {"action": "pause", "dispatched": True}, "Paused."),
        ("media_control", {"action": "stop"}, {"action": "stop", "dispatched": True}, "Stopped."),
        (
            "media_control",
            {"action": "next"},
            {"action": "next", "dispatched": True},
            "Next track.",
        ),
        (
            "media_control",
            {"action": "previous"},
            {"action": "previous", "dispatched": True},
            "Previous track.",
        ),
    ],
)
def test_each_covered_tool_has_a_template(
    name: str, arguments: dict[str, object], output: dict[str, object], reply: str
) -> None:
    assert template_reply(ToolCall("c1", name, arguments), _ok(output)) == reply


@pytest.mark.parametrize(
    ("name", "arguments", "output"),
    [
        # The tool did not report what the template would claim.
        ("set_timer", {"duration_seconds": 300}, {"timer_set": False, "duration_seconds": 300}),
        ("set_timer", {"duration_seconds": 300}, {"timer_set": True, "duration_seconds": 60}),
        ("set_timer", {"duration_seconds": 300}, {"timer_set": True}),
        ("set_timer", {"duration_seconds": 90000}, {"timer_set": True, "duration_seconds": 90000}),
        ("set_alarm", {"time": "07:30"}, {"alarm_set": True, "time": "08:30"}),
        ("set_alarm", {"time": "7:30"}, {"alarm_set": True, "time": "7:30"}),
        ("set_alarm", {"time": "25:00"}, {"alarm_set": True, "time": "25:00"}),
        ("get_battery", {}, {"level_percent": 140, "charging": False}),
        ("get_battery", {}, {"level_percent": -1, "charging": False}),
        ("get_battery", {}, {"level_percent": 50}),
        ("get_battery", {}, {"level_percent": True, "charging": False}),
        ("toggle_flashlight", {"on": True}, {"on": False}),
        ("toggle_flashlight", {"on": True}, {}),
        ("media_control", {"action": "play"}, {"action": "pause", "dispatched": True}),
        ("media_control", {"action": "play"}, {"action": "play", "dispatched": False}),
        ("media_control", {"action": "play"}, {"action": "play"}),
        # Not a covered tool.
        ("send_sms", {"to": "x", "body": "y"}, {"sent": True}),
        ("web_search", {"query": "x"}, {"results": []}),
    ],
)
def test_a_result_that_does_not_support_the_claim_gets_no_template(
    name: str, arguments: dict[str, object], output: dict[str, object]
) -> None:
    assert template_reply(ToolCall("c1", name, arguments), _ok(output)) is None


@pytest.mark.parametrize("status", ["error", "denied", "unavailable", "timeout", "cancelled"])
def test_a_non_ok_result_gets_no_template(status: str) -> None:
    result = ToolResult(status=status, error={"code": "x", "message": "m"})  # type: ignore[arg-type]
    call = ToolCall("c1", "toggle_flashlight", {"on": True})
    assert template_reply(call, result) is None


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


def _spec(name: str, *, risk: str = "low", executor: str = "client") -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"{name} tool",
        parameters={"type": "object", "additionalProperties": True},
        executor=executor,  # type: ignore[arg-type]
        risk=risk,  # type: ignore[arg-type]
    )


class _Dispatcher:
    def __init__(self, result: ToolResult) -> None:
        self._result = result
        self.seen: list[ToolCall] = []

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        self.seen.append(call)
        return self._result


def _ctx(user: str, tools: list[ToolSpec], **overrides: object) -> TurnContext:
    return TurnContext(
        chat_id="chat-1",
        project_id=None,
        history=[ModelMessage(role="user", content=user)],
        enabled_tools=tools,
        disabled_tools=[],
        now=datetime(2026, 11, 25, 12, 0, tzinfo=UTC),
        **overrides,  # type: ignore[arg-type]
    )


_TIMER_CALL = ToolCall("call_1", "set_timer", {"duration_seconds": 300})
_TIMER_OK = _ok({"timer_set": True, "duration_seconds": 300})


def _timer_script(*, text: str = "") -> ScriptedModelClient:
    return ScriptedModelClient(
        [
            ScriptedStep(text=text, tool_calls=[_TIMER_CALL], finish_reason="tool_calls"),
            ScriptedStep(text="Done, five minutes."),
        ]
    )


async def test_plain_timer_request_replies_from_the_template_in_one_model_pass() -> None:
    client = _timer_script()
    audit = InMemoryAuditLog()
    events = [
        event
        async for event in run_agent_turn(
            _ctx("Set a timer for five minutes", [_spec("set_timer")]),
            client=client,
            model=_MODEL,
            dispatcher=_Dispatcher(_TIMER_OK),
            audit=audit,
        )
    ]

    assert len(client.calls) == 1
    # The tool's activity items ride the stream ahead of the templated sentence.
    assert [e.item.state for e in events if isinstance(e, ActivityUpdate)] == ["running", "done"]
    events = [e for e in events if not isinstance(e, ActivityUpdate)]
    assert events[0] == AssistantTextDelta("Timer set for five minutes.")
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].finish_reason == "stop"
    assert len(events) == 2
    # The audit row is written exactly as for a model-phrased turn.
    (record,) = audit.list_invocations().items
    assert (record.tool_name, record.status, record.invocation_id) == ("set_timer", "ok", "call_1")
    assert record.chat_id == "chat-1"


async def test_template_turn_reports_the_first_steps_usage() -> None:
    usage = Usage(prompt_tokens=11, completion_tokens=3, total_tokens=14)
    client = ScriptedModelClient(
        [ScriptedStep(tool_calls=[_TIMER_CALL], finish_reason="tool_calls", usage=usage)]
    )
    reply = await run_agent_turn_buffered(
        _ctx("set a timer for five minutes", [_spec("set_timer")]),
        client=client,
        model=_MODEL,
        dispatcher=_Dispatcher(_TIMER_OK),
    )
    assert reply.text == "Timer set for five minutes."
    assert reply.finish_reason == "stop"
    assert reply.usage == usage


@pytest.mark.parametrize(
    ("name", "arguments", "output", "user", "reply"),
    [
        (
            "set_alarm",
            {"time": "07:30"},
            {"alarm_set": True, "time": "07:30"},
            "set an alarm for seven thirty",
            "Alarm set for 7:30 AM.",
        ),
        (
            "get_battery",
            {},
            {"level_percent": 64, "charging": True},
            "what's my battery",
            "Battery is at 64 percent and charging.",
        ),
        (
            "toggle_flashlight",
            {"on": True},
            {"on": True},
            "turn on the flashlight",
            "Flashlight on.",
        ),
        (
            "media_control",
            {"action": "pause"},
            {"action": "pause", "dispatched": True},
            "pause",
            "Paused.",
        ),
    ],
)
async def test_each_covered_tool_takes_the_template_path(
    name: str, arguments: dict[str, object], output: dict[str, object], user: str, reply: str
) -> None:
    client = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[ToolCall("c1", name, arguments)], finish_reason="tool_calls"),
            ScriptedStep(text="model reply"),
        ]
    )
    turn = await run_agent_turn_buffered(
        _ctx(user, [_spec(name)]),
        client=client,
        model=_MODEL,
        dispatcher=_Dispatcher(_ok(output)),
    )
    assert turn.text == reply
    assert len(client.calls) == 1


async def _second_pass(
    client: ScriptedModelClient,
    ctx: TurnContext,
    result: ToolResult,
) -> str:
    turn = await run_agent_turn_buffered(
        ctx, client=client, model=_MODEL, dispatcher=_Dispatcher(result)
    )
    assert len(client.calls) == 2
    return turn.text


async def test_a_failure_result_takes_the_second_model_pass() -> None:
    failed = ToolResult(status="error", error={"code": "alarms_denied", "message": "no"})
    text = await _second_pass(
        _timer_script(), _ctx("set a timer for five minutes", [_spec("set_timer")]), failed
    )
    assert text == "Done, five minutes."


async def test_an_unsupported_ok_result_takes_the_second_model_pass() -> None:
    odd = _ok({"timer_set": True, "duration_seconds": 60})
    text = await _second_pass(
        _timer_script(), _ctx("set a timer for five minutes", [_spec("set_timer")]), odd
    )
    assert text == "Done, five minutes."


async def test_a_step_that_streamed_text_takes_the_second_model_pass() -> None:
    client = _timer_script(text="Sure, setting that. ")
    text = await _second_pass(
        client, _ctx("set a timer for five minutes", [_spec("set_timer")]), _TIMER_OK
    )
    assert text == "Sure, setting that. Done, five minutes."


async def test_an_uncovered_tool_takes_the_second_model_pass() -> None:
    call = ToolCall("c1", "calendar_read", {})
    client = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[call], finish_reason="tool_calls"),
            ScriptedStep(text="You are free."),
        ]
    )
    text = await _second_pass(
        client, _ctx("what is on my calendar", [_spec("calendar_read")]), _ok({"events": []})
    )
    assert text == "You are free."


async def test_two_calls_in_one_step_take_the_second_model_pass() -> None:
    other = ToolCall("call_2", "toggle_flashlight", {"on": True})
    client = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[_TIMER_CALL, other], finish_reason="tool_calls"),
            ScriptedStep(text="Both done."),
        ]
    )

    class _Both:
        async def dispatch(
            self,
            call: ToolCall,
            spec: ToolSpec,
            *,
            requires_confirmation: bool,
            peer_id: str | None = None,
            on_confirm_wait: Callable[[], None] | None = None,
        ) -> ToolResult:
            return _TIMER_OK if call.name == "set_timer" else _ok({"on": True})

    turn = await run_agent_turn_buffered(
        _ctx("set a timer for five minutes", [_spec("set_timer"), _spec("toggle_flashlight")]),
        client=client,
        model=_MODEL,
        dispatcher=_Both(),
    )
    assert len(client.calls) == 2
    assert turn.text == "Both done."


async def test_second_step_call_after_an_uncovered_first_step_uses_the_model() -> None:
    first = ToolCall("call_0", "calendar_read", {})
    client = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[first], finish_reason="tool_calls"),
            ScriptedStep(tool_calls=[_TIMER_CALL], finish_reason="tool_calls"),
            ScriptedStep(text="All set."),
        ]
    )

    class _Either:
        async def dispatch(
            self,
            call: ToolCall,
            spec: ToolSpec,
            *,
            requires_confirmation: bool,
            peer_id: str | None = None,
            on_confirm_wait: Callable[[], None] | None = None,
        ) -> ToolResult:
            return _TIMER_OK if call.name == "set_timer" else _ok({"events": []})

    turn = await run_agent_turn_buffered(
        _ctx(
            "set a timer for five minutes",
            [_spec("set_timer"), _spec("calendar_read")],
        ),
        client=client,
        model=_MODEL,
        dispatcher=_Either(),
    )
    assert len(client.calls) == 3
    assert turn.text == "All set."


async def test_a_high_risk_tool_never_takes_the_template_path() -> None:
    text = await _second_pass(
        _timer_script(),
        _ctx("set a timer for five minutes", [_spec("set_timer", risk="high")]),
        ToolResult(status="ok", output=_TIMER_OK.output, decision="approved"),
    )
    assert text == "Done, five minutes."


async def test_a_confirm_always_override_never_takes_the_template_path() -> None:
    text = await _second_pass(
        _timer_script(),
        _ctx(
            "set a timer for five minutes",
            [_spec("set_timer")],
            confirm_overrides_global={"set_timer": "always"},
        ),
        ToolResult(status="ok", output=_TIMER_OK.output, decision="approved"),
    )
    assert text == "Done, five minutes."


async def test_ok_without_a_recorded_approval_is_not_a_success() -> None:
    # Consent was required but the result carries no approval: the loop coerces it to
    # an error, so the template path must see that and leave the reply to the model.
    text = await _second_pass(
        _timer_script(),
        _ctx(
            "set a timer for five minutes",
            [_spec("set_timer")],
            confirm_overrides_chat={"set_timer": "always"},
        ),
        _TIMER_OK,
    )
    assert text == "Done, five minutes."


@pytest.mark.parametrize(
    "user",
    [
        "set a timer for ten minutes and then tell me what to cook",
        "set a timer for five minutes but don't start it",
        "set a timer for five minutes tomorrow",
        "set a timer for " + "very " * 15 + "long",
    ],
)
async def test_a_vetoed_or_long_request_takes_the_second_model_pass(user: str) -> None:
    text = await _second_pass(_timer_script(), _ctx(user, [_spec("set_timer")]), _TIMER_OK)
    assert text == "Done, five minutes."


async def test_the_screen_reads_the_latest_user_message_without_the_turn_note() -> None:
    client = _timer_script()
    ctx = _ctx("what did I ask before and then", [_spec("set_timer")])
    ctx.history = [
        ModelMessage(role="user", content="earlier, cancel everything and then some"),
        ModelMessage(role="assistant", content="ok"),
        ModelMessage(role="user", content="set a timer for five minutes"),
    ]
    turn = await run_agent_turn_buffered(
        ctx, client=client, model=_MODEL, dispatcher=_Dispatcher(_TIMER_OK)
    )
    assert turn.text == "Timer set for five minutes."
    assert len(client.calls) == 1


async def test_the_template_turn_adds_only_the_call_and_its_result_to_the_model_input() -> None:
    client = ScriptedModelClient(
        [ScriptedStep(tool_calls=[_TIMER_CALL], finish_reason="tool_calls")]
    )
    await run_agent_turn_buffered(
        _ctx("set a timer for five minutes", [_spec("set_timer")]),
        client=client,
        model=_MODEL,
        dispatcher=_Dispatcher(_TIMER_OK),
    )
    # The fake records its live message list, so it shows what the loop ended with:
    # one system message, the unchanged user message, the call and its result. The
    # template text is never appended to the model input.
    messages = client.calls[0].messages
    assert [m.role for m in messages] == ["system", "user", "assistant", "tool"]
    assert (messages[1].content or "").startswith("set a timer for five minutes")
    assert all("Timer set for" not in (m.content or "") for m in messages)


async def test_project_instructions_take_the_second_model_pass() -> None:
    text = await _second_pass(
        _timer_script(),
        _ctx(
            "set a timer for five minutes",
            [_spec("set_timer")],
            project_instructions="Always answer in Spanish.",
        ),
        _TIMER_OK,
    )
    assert text == "Done, five minutes."


async def test_a_medium_risk_tool_never_takes_the_template_path() -> None:
    # `confirm: never` on a medium tool resolves requires_confirmation to false, so
    # only the risk check keeps it off the template path.
    text = await _second_pass(
        _timer_script(),
        _ctx(
            "set a timer for five minutes",
            [_spec("set_timer", risk="med")],
            confirm_overrides_global={"set_timer": "never"},
        ),
        _TIMER_OK,
    )
    assert text == "Done, five minutes."


# ---------------------------------------------------------------------------
# Through the HTTP layer
# ---------------------------------------------------------------------------


async def test_streamed_template_is_stored_as_streamed_and_titles_the_chat(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    dispatcher = _Dispatcher(_TIMER_OK)
    audit = InMemoryAuditLog()
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", dispatcher)
    monkeypatch.setattr("orchestrator.main._audit_log", audit)
    scripted = ScriptedModelClient(
        matcher=lambda request: (
            ScriptedStep(text="Timer five")
            if is_title_request(request)
            else ScriptedStep(tool_calls=[_TIMER_CALL], finish_reason="tool_calls")
        )
    )
    app.dependency_overrides[get_model_client] = lambda: scripted
    try:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "sotto",
                "stream": True,
                "messages": [{"role": "user", "content": "set a timer for five minutes"}],
            },
        )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    body = response.text
    assert body.rstrip().endswith("data: [DONE]")
    streamed = ""
    for line in body.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            for choice in json.loads(line[6:]).get("choices", []):
                streamed += choice.get("delta", {}).get("content") or ""
    assert streamed == "Timer set for five minutes."
    (chat,) = isolated_store.list_chats().items
    messages = isolated_store.list_messages(chat.id).items
    assert [(m.role, m.content) for m in messages] == [
        ("user", "set a timer for five minutes"),
        ("assistant", streamed),
    ]
    (record,) = audit.list_invocations().items
    assert record.tool_name == "set_timer"
    assert record.chat_id == chat.id
    # One request for the turn plus one for the title; no second reply pass.
    reply_calls = [c for c in scripted.calls if not is_title_request(c)]
    assert len(reply_calls) == 1
    assert any(is_title_request(c) for c in scripted.calls)


_SECOND_ACTION = "turn on the flashlight"
_FIRST = "set a timer for five minutes"


@pytest.mark.parametrize(
    "separator",
    [
        "\n",
        "\n\n",
        "\r\n",
        "\u0085",
        "\u2028",
        "\u2029",
        "\uff0c",  # full-width comma
        "\u3002",  # ideographic full stop
        "\u3001",  # ideographic comma
        "\uff61",  # half-width ideographic full stop
        "\uff1b",  # full-width semicolon
        "\u037e",  # Greek question mark, drawn as a semicolon
        "\uff0e",  # full-width full stop
        "\u2024",  # one dot leader
        "\u2025",  # two dot leader
        "\u2026",  # ellipsis
        "\u061f",  # Arabic question mark
        "\u06d4",  # Urdu full stop
        "\u0964",  # Devanagari danda
        "\u0965",  # Devanagari double danda
        "\u203d",  # interrobang
        "\u2e2e",  # reversed question mark
        "\u0589",  # Armenian full stop
        "\u1362",  # Ethiopic full stop
        "\u000b",  # vertical tab (str.splitlines splits on it)
        "\u000c",  # form feed
        "\u001c",  # file separator
        "\u061b",  # Arabic semicolon
        "\u060c",  # Arabic comma
        "\uff01",  # full-width exclamation mark
        "\uff1f",  # full-width question mark
        "\uff1a",  # full-width colon
    ],
)
def test_screen_declines_a_second_action_after_any_break(separator: str) -> None:
    assert screen_request(f"{_FIRST}{separator}{_SECOND_ACTION}") is False
    assert screen_request(f"{_FIRST} {separator} {_SECOND_ACTION}") is False


@pytest.mark.parametrize("ending", ["\n", "\u3002", "\uff01", "\u2026", " \n\n"])
def test_screen_allows_a_break_only_at_the_end(ending: str) -> None:
    assert screen_request(f"{_FIRST}{ending}") is True


def test_screen_reads_full_width_digits_as_digits() -> None:
    assert screen_request("wake me up at \uff17\uff1a\uff13\uff10") is True
    assert screen_request("set a timer for \uff12\uff0e\uff15 minutes") is True


@pytest.mark.parametrize(
    "text",
    [
        "set an alarm for 7:30 a.m.",
        "set an alarm for 7:30 p.m.",
        "Set an alarm for 7:30 A.M.",
        "please set an alarm for 7:30 p.m. thank you",
        "set an alarm for 7:30 a.m",
    ],
)
def test_dotted_meridiems_do_not_decline_an_alarm(text: str) -> None:
    assert screen_request(text) is True


def test_a_dotted_meridiem_does_not_hide_a_second_sentence() -> None:
    assert screen_request("set an alarm for 7:30 a.m. turn on the flashlight, now") is False
    assert screen_request("set an alarm for 7:30 a.m.\nturn on the flashlight") is False


@pytest.mark.parametrize(
    "text",
    [
        "set a timer for five minutes \uff41\uff4e\uff44 turn on the flashlight",
        "\uff44\uff4f\uff4e\u2019t pause",
        "\uff4e\uff4f\uff54 now pause",
        "\uff23\uff41\uff4e\uff43\uff45\uff4c the timer",
        "\uff54\uff45\uff58\uff54 mom",
    ],
)
def test_full_width_veto_words_are_caught(text: str) -> None:
    assert screen_request(text) is False


def test_full_width_plain_request_still_passes() -> None:
    assert screen_request("\uff50\uff41\uff55\uff53\uff45") is True
