# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the agent loop's tool-dispatch loop (agent-loop.md section 8).

These drive ``run_agent_turn`` with an injected :class:`ToolDispatcher` and an
:class:`AuditLog`, so the multi-step loop, the audit wiring, and the risk-tier
confirmation gate are exercised with no network, no model, and no device. The
legacy single-step behavior (no dispatcher) keeps its own coverage in
``test_agent.py``.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from orchestrator.agent import run_agent_turn, run_agent_turn_buffered
from orchestrator.audit import InMemoryAuditLog
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    ModelMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnContext,
)

# The backend tag the turns in this module run on.
_MODEL = "tag-x"


def _spec(name: str, *, executor: str, risk: str) -> ToolSpec:
    """Build a callable ToolSpec for the loop.

    The closed schema declares the optional string fields these dispatch tests
    pass as arguments (``query``/``to``/``body``), so a well-formed sample call
    validates and the tests exercise dispatch mechanics rather than the argument
    validator (which has its own coverage in test_phase4_review_fixes.py).
    """
    return ToolSpec(
        name=name,
        description=f"{name} tool",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "to": {"type": "string"},
                "body": {"type": "string"},
            },
            "additionalProperties": False,
        },
        executor=executor,  # type: ignore[arg-type]
        risk=risk,  # type: ignore[arg-type]
    )


class RecordingDispatcher:
    """A ToolDispatcher that returns a canned result and records what it saw."""

    def __init__(self, result_for: dict[str, ToolResult]) -> None:
        """Initialize with a per-tool result map.

        Arguments:
            result_for: Tool name to the ToolResult dispatch returns for it.
        """
        self._result_for = result_for
        self.seen: list[tuple[ToolCall, bool]] = []
        self.peers: list[str | None] = []

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        """Record the call and return the canned result for its name."""
        self.seen.append((call, requires_confirmation))
        self.peers.append(peer_id)
        return self._result_for[call.name]


def _ctx(history: list[ModelMessage], enabled: list[ToolSpec]) -> TurnContext:
    """Build a TurnContext with the given enabled tools."""
    return TurnContext(
        chat_id="chat-1",
        project_id=None,
        history=history,
        enabled_tools=enabled,
        disabled_tools=[],
    )


async def test_server_tool_result_feeds_back_into_reply() -> None:
    """A low-risk server tool runs, its result is appended, and the model answers."""
    web = _spec("web_search", executor="server", risk="low")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "web_search", {"query": "weather"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="It is sunny.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher(
        {"web_search": ToolResult(status="ok", output={"results": ["sunny"]})}
    )
    audit = InMemoryAuditLog()

    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="weather?")], [web]),
        client=client,
        model=_MODEL,
        dispatcher=dispatcher,
        audit=audit,
    )

    assert reply.text == "It is sunny."
    assert reply.finish_reason == "stop"
    # Every model step of the dispatch loop runs on the caller's tag.
    assert [call.model for call in client.calls] == [_MODEL, _MODEL]
    # The tool result was fed back before the second model call.
    second = client.calls[1].messages
    tool_msgs = [m for m in second if m.role == "tool"]
    assert tool_msgs and tool_msgs[-1].tool_call_id == "call_1"
    assert json.loads(tool_msgs[-1].content or "") == {"results": ["sunny"]}
    # A low-risk server tool never asks for confirmation.
    assert dispatcher.seen == [(ToolCall("call_1", "web_search", {"query": "weather"}), False)]
    # It produced exactly one audit invocation, mac-side, ok, no decision.
    records = audit.list_invocations().items
    assert len(records) == 1
    rec = records[0]
    assert (rec.tool_name, rec.executor, rec.risk, rec.status) == (
        "web_search",
        "mac",
        "low",
        "ok",
    )
    assert rec.requires_confirmation is False
    assert rec.decision is None
    assert rec.invocation_id == "call_1"


_DECLINED = ToolResult(
    status="denied", decision="denied", error={"code": "user_denied", "message": "User declined."}
)


async def _run_declined_scenario(
    first: ScriptedStep, results: dict[str, ToolResult], tools: list[ToolSpec]
):
    client = ScriptedModelClient([first, ScriptedStep(text="Handled.", finish_reason="stop")])
    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="text mom")], tools),
        client=client,
        model=_MODEL,
        dispatcher=RecordingDispatcher(results),
        audit=InMemoryAuditLog(),
    )
    return reply, client


async def test_policy_refusal_still_goes_back_to_the_model() -> None:
    """A denial that is not the owner's decline is not answered with the fixed line."""
    sms = _spec("send_sms", executor="client", risk="high")
    refused = ToolResult(status="denied", error={"code": "policy", "message": "Not allowed."})
    reply, client = await _run_declined_scenario(
        ScriptedStep(
            tool_calls=[ToolCall("call_1", "send_sms", {"to": "Mom", "body": "late"})],
            finish_reason="tool_calls",
        ),
        {"send_sms": refused},
        [sms],
    )

    assert reply.text == "Handled."
    assert len(client.calls) == 2


async def test_a_decline_beside_an_approved_call_still_reaches_the_model() -> None:
    """The model must narrate the call that did run, so a mixed batch is not cut short."""
    sms = _spec("send_sms", executor="client", risk="high")
    timer = _spec("set_timer", executor="client", risk="low")
    reply, client = await _run_declined_scenario(
        ScriptedStep(
            tool_calls=[
                ToolCall("call_1", "send_sms", {"to": "Mom", "body": "late"}),
                ToolCall("call_2", "set_timer", {"seconds": 600}),
            ],
            finish_reason="tool_calls",
        ),
        {"send_sms": _DECLINED, "set_timer": ToolResult(status="ok", output={})},
        [sms, timer],
    )

    assert reply.text == "Handled."
    assert len(client.calls) == 2


async def test_a_decline_after_streamed_lead_in_text_is_not_glued_to_it() -> None:
    """Lead-in text that said the action was happening must not sit in front of "Okay."."""
    sms = _spec("send_sms", executor="client", risk="high")
    reply, client = await _run_declined_scenario(
        ScriptedStep(
            text="Texting Mom now.",
            tool_calls=[ToolCall("call_1", "send_sms", {"to": "Mom", "body": "late"})],
            finish_reason="tool_calls",
        ),
        {"send_sms": _DECLINED},
        [sms],
    )

    assert "Okay." not in reply.text
    assert len(client.calls) == 2


async def test_a_decline_in_a_later_round_still_reaches_the_model() -> None:
    """Results the owner has not heard yet (a timer set in round one) must be reported."""
    sms = _spec("send_sms", executor="client", risk="high")
    timer = _spec("set_timer", executor="client", risk="low")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                text="Setting the timer, then texting Mom.",
                tool_calls=[ToolCall("call_1", "set_timer", {"seconds": 600})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(
                tool_calls=[ToolCall("call_2", "send_sms", {"to": "Mom", "body": "late"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text=" Timer set, text not sent.", finish_reason="stop"),
        ]
    )
    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="timer and text mom")], [sms, timer]),
        client=client,
        model=_MODEL,
        dispatcher=RecordingDispatcher(
            {"send_sms": _DECLINED, "set_timer": ToolResult(status="ok", output={})}
        ),
        audit=InMemoryAuditLog(),
    )

    assert reply.text.endswith("Timer set, text not sent.")
    assert len(client.calls) == 3


async def test_high_risk_client_tool_denied_without_consent() -> None:
    """A high-risk client tool denied at the phone yields a denied result and audit."""
    sms = _spec("send_sms", executor="client", risk="high")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "send_sms", {"to": "Mom", "body": "late"})],
                finish_reason="tool_calls",
            ),
        ]
    )
    dispatcher = RecordingDispatcher(
        {
            "send_sms": ToolResult(
                status="denied",
                decision="denied",
                error={"code": "user_denied", "message": "User declined."},
            )
        }
    )
    audit = InMemoryAuditLog()

    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="text mom")], [sms]),
        client=client,
        model=_MODEL,
        dispatcher=dispatcher,
        audit=audit,
    )

    # A human decline ends the turn with the fixed line and no second model call.
    assert reply.text == "Okay."
    assert len(client.calls) == 1
    # The high-risk call was dispatched with confirmation required.
    assert dispatcher.seen[0][1] is True
    rec = audit.list_invocations().items[0]
    assert (rec.tool_name, rec.executor, rec.risk, rec.status) == (
        "send_sms",
        "phone",
        "high",
        "denied",
    )
    assert rec.requires_confirmation is True
    assert rec.decision == "denied"
    assert rec.error_code == "user_denied"


async def test_high_risk_client_tool_succeeds_after_consent() -> None:
    """An approved high-risk client tool runs, feeds back, and is audited approved."""
    sms = _spec("send_sms", executor="client", risk="high")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "send_sms", {"to": "Mom", "body": "late"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Sent.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher(
        {"send_sms": ToolResult(status="ok", output={"delivered": True}, decision="approved")}
    )
    audit = InMemoryAuditLog()

    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="text mom")], [sms]),
        client=client,
        model=_MODEL,
        dispatcher=dispatcher,
        audit=audit,
    )

    assert reply.text == "Sent."
    rec = audit.list_invocations().items[0]
    assert (rec.status, rec.decision, rec.requires_confirmation) == ("ok", "approved", True)


async def test_unknown_tool_is_unavailable_and_not_dispatched() -> None:
    """A call to a tool absent from enabled_tools is refused without a dispatch."""
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "ghost_tool", {})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="I cannot do that.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher({})
    audit = InMemoryAuditLog()

    await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="do ghost")], []),
        client=client,
        model=_MODEL,
        dispatcher=dispatcher,
        audit=audit,
    )

    # The dispatcher was never asked to run an unknown tool.
    assert dispatcher.seen == []
    tool_msg = next(m for m in client.calls[1].messages if m.role == "tool")
    assert json.loads(tool_msg.content or "")["status"] == "unavailable"
    # The audit row does not invent an executor or tier for an unknown tool.
    rec = audit.list_invocations().items[0]
    assert (rec.status, rec.executor, rec.risk) == ("unavailable", "unknown", "unknown")


async def test_zero_iteration_budget_ends_without_a_model_call() -> None:
    """A degenerate max_tool_iterations of 0 yields 'length' with no model call.

    agent-loop.md section 8.1 uses ``range(ctx.max_tool_iterations)``, so a budget
    of 0 never enters the loop: the turn ends immediately without querying the
    model, rather than being silently promoted to a single step.
    """
    web = _spec("web_search", executor="server", risk="low")
    client = ScriptedModelClient([])
    dispatcher = RecordingDispatcher({})

    ctx = TurnContext(
        chat_id="chat-1",
        project_id=None,
        history=[ModelMessage(role="user", content="hi")],
        enabled_tools=[web],
        disabled_tools=[],
        max_tool_iterations=0,
    )
    events = [
        e async for e in run_agent_turn(ctx, client=client, model=_MODEL, dispatcher=dispatcher)
    ]

    from orchestrator.model.types import TurnCompleted

    assert client.calls == []
    assert len(events) == 1
    assert isinstance(events[0], TurnCompleted)
    assert events[0].finish_reason == "length"


async def test_dispatch_loop_caps_runaway_iterations() -> None:
    """The loop stops at max_tool_iterations if the model keeps calling tools."""
    web = _spec("web_search", executor="server", risk="low")
    # The model always asks for another tool call; the loop must not spin forever.
    client = ScriptedModelClient(
        matcher=lambda _r: ScriptedStep(
            tool_calls=[ToolCall("call_x", "web_search", {"query": "again"})],
            finish_reason="tool_calls",
        )
    )
    dispatcher = RecordingDispatcher({"web_search": ToolResult(status="ok", output={})})

    ctx = TurnContext(
        chat_id="chat-1",
        project_id=None,
        history=[ModelMessage(role="user", content="loop")],
        enabled_tools=[web],
        disabled_tools=[],
        max_tool_iterations=3,
    )
    events = [
        e async for e in run_agent_turn(ctx, client=client, model=_MODEL, dispatcher=dispatcher)
    ]

    from orchestrator.model.types import TurnCompleted

    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].finish_reason == "length"
    assert len(dispatcher.seen) == 3


async def test_chatless_turn_audits_a_null_chat_id() -> None:
    """A turn with no chat records the invocation as chatless, not as chat "".

    A ``store: false`` completion (api.md 7.5) resolves no chat, so its tool calls
    are chatless invocations. ``ToolInvocation.chat_id`` is documented as "the
    owning chat, or None for a chatless invocation" (tools.md section 7.1), and
    the chatless filter is ``list_invocations(chat_id=None)``. Recording an empty
    string instead would hide the row from that filter and from every chat-scoped
    query at once.
    """
    web = _spec("web_search", executor="server", risk="low")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "web_search", {"query": "weather"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="It is sunny.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher({"web_search": ToolResult(status="ok", output={})})
    audit = InMemoryAuditLog()

    ctx = TurnContext(
        chat_id=None,
        project_id=None,
        history=[ModelMessage(role="user", content="weather?")],
        enabled_tools=[web],
        disabled_tools=[],
    )
    await run_agent_turn_buffered(
        ctx, client=client, model=_MODEL, dispatcher=dispatcher, audit=audit
    )

    records = audit.list_invocations().items
    assert len(records) == 1
    assert records[0].chat_id is None
    assert audit.list_invocations(chat_id=None).items == records


async def test_turn_peer_id_reaches_the_dispatcher() -> None:
    """The agent loop passes the turn's verified peer id to ``dispatch``."""
    battery = _spec("get_battery", executor="client", risk="low")
    for peer in ("phone-a", None):
        client = ScriptedModelClient(
            [
                ScriptedStep(
                    tool_calls=[ToolCall("call_1", "get_battery", {})],
                    finish_reason="tool_calls",
                ),
                ScriptedStep(text="Done.", finish_reason="stop"),
            ]
        )
        dispatcher = RecordingDispatcher({"get_battery": ToolResult(status="ok", output={})})
        ctx = _ctx([ModelMessage(role="user", content="battery?")], [battery])
        ctx.peer_id = peer
        await run_agent_turn_buffered(ctx, client=client, model=_MODEL, dispatcher=dispatcher)
        assert dispatcher.peers == [peer]
