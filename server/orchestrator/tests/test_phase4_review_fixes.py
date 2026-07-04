# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Regression tests for the Phase 4 review findings (dispatch, consent, audit).

Each test pins one confirmed finding so the gate catches a regression:
- #1/#3/#4 model-supplied arguments are schema-validated before dispatch; a bad
  call is never dispatched and is audited with the real (rejected) status.
- #2/#5/#11 the per-scope confirm override is honored through the canonical
  resolver, so an escalated lower-risk tool gates on confirmation.
- #6 usage accumulates across a multi-step tool-dispatch turn.
- #8 a required confirmation that comes back without a recorded approval is
  rejected server-side rather than trusted.
- #10 the verified peer NodeId lands on the audit row.

The model and the phone are the two faked boundaries (testing.md section 1): a
deterministic ``ScriptedModelClient`` and a fake ``ToolDispatcher``.
"""

from __future__ import annotations

import json

from orchestrator.agent import run_agent_turn, run_agent_turn_buffered
from orchestrator.audit import InMemoryAuditLog
from orchestrator.model.router import ModelRouter
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    ModelMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnCompleted,
    TurnContext,
)
from orchestrator.schemas import Usage


def _router() -> ModelRouter:
    """Build a router with distinct tags so the resolved tier is observable."""
    return ModelRouter({"fast": "tag-fast", "quality": "tag-quality", "edge": "tag-edge"})


def _spec(
    name: str,
    *,
    executor: str = "client",
    risk: str = "low",
    properties: dict | None = None,
    required: list[str] | None = None,
) -> ToolSpec:
    """Build a callable ToolSpec with a closed argument schema."""
    schema: dict = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return ToolSpec(
        name=name,
        description=f"{name} tool",
        parameters=schema,
        executor=executor,  # type: ignore[arg-type]
        risk=risk,  # type: ignore[arg-type]
    )


class RecordingDispatcher:
    """A ToolDispatcher that returns a canned result and records what it saw."""

    def __init__(self, result_for: dict[str, ToolResult]) -> None:
        """Initialize with a per-tool result map."""
        self._result_for = result_for
        self.seen: list[tuple[ToolCall, bool]] = []

    async def dispatch(
        self, call: ToolCall, spec: ToolSpec, *, requires_confirmation: bool
    ) -> ToolResult:
        """Record the call and return the canned result for its name."""
        self.seen.append((call, requires_confirmation))
        return self._result_for[call.name]


def _ctx(history: list[ModelMessage], enabled: list[ToolSpec], **kwargs) -> TurnContext:
    """Build a TurnContext with the given enabled tools and optional overrides."""
    return TurnContext(
        chat_id="chat-1",
        project_id=None,
        history=history,
        enabled_tools=enabled,
        disabled_tools=[],
        **kwargs,
    )


async def test_invalid_arguments_are_not_dispatched_and_audited_error() -> None:
    """A call violating the closed schema is refused before dispatch (#1/#3/#4)."""
    # send_sms requires ``to`` and ``body``; the model omits ``body`` and adds an
    # extra field the closed schema forbids.
    sms = _spec(
        "send_sms",
        executor="client",
        risk="high",
        properties={"to": {"type": "string"}, "body": {"type": "string"}},
        required=["to", "body"],
    )
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "send_sms", {"to": "Mom", "evil": "x"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="I could not do that.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher({})
    audit = InMemoryAuditLog()

    await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="text mom")], [sms]),
        client=client,
        router=_router(),
        dispatcher=dispatcher,
        audit=audit,
    )

    # The bad call never reached the executor or the consent gate.
    assert dispatcher.seen == []
    tool_msg = next(m for m in client.calls[1].messages if m.role == "tool")
    payload = json.loads(tool_msg.content or "")
    assert payload["status"] == "error"
    assert "invalid arguments" in payload["message"]
    # The audit trail records the rejected call, not a phantom "ok".
    rec = audit.list_invocations().items[0]
    assert rec.status == "error"
    assert rec.error_code == "invalid_arguments"


async def test_valid_arguments_are_dispatched() -> None:
    """A schema-valid call is dispatched normally (validation is not overzealous)."""
    sms = _spec(
        "send_sms",
        executor="client",
        risk="high",
        properties={"to": {"type": "string"}, "body": {"type": "string"}},
        required=["to", "body"],
    )
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "send_sms", {"to": "Mom", "body": "hi"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Sent.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher(
        {"send_sms": ToolResult(status="ok", output={"delivered": True}, decision="approved")}
    )
    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="text mom")], [sms]),
        client=client,
        router=_router(),
        dispatcher=dispatcher,
        audit=InMemoryAuditLog(),
    )
    assert reply.text == "Sent."
    assert dispatcher.seen and dispatcher.seen[0][0].name == "send_sms"


async def test_confirm_override_escalates_low_risk_tool() -> None:
    """A chat-scope 'always' override gates a low-risk tool (#2/#5/#11)."""
    timer = _spec("set_timer", executor="client", risk="low")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "set_timer", {})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Timer set.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher(
        {"set_timer": ToolResult(status="ok", output={"ok": True}, decision="approved")}
    )
    audit = InMemoryAuditLog()

    await run_agent_turn_buffered(
        _ctx(
            [ModelMessage(role="user", content="timer")],
            [timer],
            confirm_overrides_chat={"set_timer": "always"},
        ),
        client=client,
        router=_router(),
        dispatcher=dispatcher,
        audit=audit,
    )

    # Despite being low-risk, the escalated tool was dispatched with confirmation.
    assert dispatcher.seen[0][1] is True
    assert audit.list_invocations().items[0].requires_confirmation is True


async def test_confirm_override_never_downgrades_high_risk_tool() -> None:
    """A project-scope 'never' override suppresses a high-risk confirmation (#2/#5)."""
    sms = _spec("send_sms", executor="client", risk="high")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "send_sms", {})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Sent.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher(
        {"send_sms": ToolResult(status="ok", output={"delivered": True})}
    )
    await run_agent_turn_buffered(
        _ctx(
            [ModelMessage(role="user", content="text")],
            [sms],
            confirm_overrides_project={"send_sms": "never"},
        ),
        client=client,
        router=_router(),
        dispatcher=dispatcher,
        audit=InMemoryAuditLog(),
    )
    assert dispatcher.seen[0][1] is False


async def test_usage_accumulates_across_tool_iterations() -> None:
    """Multi-step turns sum usage rather than reporting only the last step (#6)."""
    web = _spec("web_search", executor="server", risk="low")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "web_search", {})],
                finish_reason="tool_calls",
                usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            ),
            ScriptedStep(
                text="Done.",
                finish_reason="stop",
                usage=Usage(prompt_tokens=20, completion_tokens=7, total_tokens=27),
            ),
        ]
    )
    dispatcher = RecordingDispatcher({"web_search": ToolResult(status="ok", output={})})

    events = [
        e
        async for e in run_agent_turn(
            _ctx([ModelMessage(role="user", content="hi")], [web]),
            client=client,
            router=_router(),
            dispatcher=dispatcher,
        )
    ]
    completed = next(e for e in events if isinstance(e, TurnCompleted))
    assert completed.usage.prompt_tokens == 30
    assert completed.usage.completion_tokens == 12
    assert completed.usage.total_tokens == 42


async def test_ok_without_recorded_approval_is_rejected() -> None:
    """A required confirmation returning ok with no approval is coerced (#8)."""
    sms = _spec("send_sms", executor="client", risk="high")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "send_sms", {})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Okay.", finish_reason="stop"),
        ]
    )
    # A buggy round-trip: ok status but no recorded decision on a call that
    # required confirmation.
    dispatcher = RecordingDispatcher(
        {"send_sms": ToolResult(status="ok", output={"delivered": True}, decision=None)}
    )
    audit = InMemoryAuditLog()

    await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="text")], [sms]),
        client=client,
        router=_router(),
        dispatcher=dispatcher,
        audit=audit,
    )

    # The model never sees a phantom success; the audit row is internally
    # consistent (no ok/approved without a recorded decision).
    tool_msg = next(m for m in client.calls[1].messages if m.role == "tool")
    assert json.loads(tool_msg.content or "")["status"] != "ok"
    rec = audit.list_invocations().items[0]
    assert not (rec.status == "ok" and rec.decision is None and rec.requires_confirmation)


async def test_peer_id_is_recorded_on_the_audit_row() -> None:
    """The verified peer NodeId is attributed on the invocation record (#10)."""
    web = _spec("web_search", executor="server", risk="low")
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "web_search", {})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Done.", finish_reason="stop"),
        ]
    )
    dispatcher = RecordingDispatcher({"web_search": ToolResult(status="ok", output={})})
    audit = InMemoryAuditLog()

    await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="hi")], [web], peer_id="node-abc"),
        client=client,
        router=_router(),
        dispatcher=dispatcher,
        audit=audit,
    )
    assert audit.list_invocations().items[0].peer_id == "node-abc"
