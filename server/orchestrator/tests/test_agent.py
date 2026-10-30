# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the single-turn agent loop.

These drive run_agent_turn with deterministic in-process model clients and an
injected ModelRouter, so no network or model is needed. They assert tier
resolution, prompt assembly from the turn history, streamed event handling, and
the buffered shim, per docs/specs/agent-loop.md sections 5, 6, and 7.
"""

from __future__ import annotations

from orchestrator.agent import (
    BASE_SYSTEM_PROMPT,
    PromptAssembler,
    run_agent_turn,
    run_agent_turn_buffered,
)
from orchestrator.model.router import ModelRouter
from orchestrator.model.testing import EchoModelClient, ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    AssistantTextDelta,
    ModelMessage,
    ToolCall,
    TurnCompleted,
    TurnContext,
)


def _router() -> ModelRouter:
    """Build a router with distinct tags so the resolved tier is observable."""
    return ModelRouter({"fast": "tag-fast", "quality": "tag-quality", "edge": "tag-edge"})


def _ctx(history: list[ModelMessage], **overrides: object) -> TurnContext:
    """Build a TurnContext around a history, overriding named fields."""
    base: dict[str, object] = {
        "chat_id": "chat-1",
        "project_id": None,
        "history": history,
        "enabled_tools": [],
        "disabled_tools": [],
    }
    base.update(overrides)
    return TurnContext(**base)  # type: ignore[arg-type]


async def _drain(ctx: TurnContext, *, client: object, router: ModelRouter) -> list[object]:
    """Collect every event the loop yields for a turn."""
    events: list[object] = []
    async for event in run_agent_turn(ctx, client=client, router=router):  # type: ignore[arg-type]
        events.append(event)
    return events


async def test_returns_scripted_assistant_text() -> None:
    """The buffered shim returns the assistant text the model produced."""
    client = ScriptedModelClient([ScriptedStep(text="Paris.", finish_reason="stop")])

    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="capital of France?")]),
        client=client,
        router=_router(),
    )

    assert reply.text == "Paris."
    assert reply.finish_reason == "stop"


async def test_streamed_chunks_are_concatenated() -> None:
    """Text split across many TextDelta events is reassembled in order."""
    long_text = "Three items are left: copy review, the pricing page, and final QA."
    client = ScriptedModelClient([ScriptedStep(text=long_text, chunk_size=4)])

    reply = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="what is left?")]),
        client=client,
        router=_router(),
    )

    assert reply.text == long_text


async def test_buffered_turn_surfaces_error_finish_reason() -> None:
    """A backend-error turn surfaces finish_reason 'error', not a silent 'stop'.

    The non-streaming endpoint relies on this to return 502 instead of a 200 with
    empty content (api.md section 9.1).
    """
    client = ScriptedModelClient([ScriptedStep(text="", finish_reason="error")])

    result = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="hi")]), client=client, router=_router()
    )

    assert result.finish_reason == "error"
    assert result.text == ""


async def test_buffered_turn_preserves_length_finish_reason() -> None:
    """A truncated turn reports 'length', not a defaulted 'stop' (api.md 8.1)."""
    client = ScriptedModelClient([ScriptedStep(text="partial", finish_reason="length")])

    result = await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="hi")]), client=client, router=_router()
    )

    assert result.finish_reason == "length"
    assert result.text == "partial"


async def test_streaming_yields_text_deltas_then_one_completion() -> None:
    """The loop streams AssistantTextDelta events, then exactly one TurnCompleted."""
    client = ScriptedModelClient([ScriptedStep(text="ok", finish_reason="stop")])

    events = await _drain(
        _ctx([ModelMessage(role="user", content="hi")]),
        client=client,
        router=_router(),
    )

    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].finish_reason == "stop"
    assert all(isinstance(e, AssistantTextDelta) for e in events[:-1])
    assert "".join(e.text for e in events[:-1]) == "ok"


async def test_prompt_assembly_prepends_base_system_prompt() -> None:
    """The assembled request leads with the SOTTO base system prompt."""
    client = ScriptedModelClient([ScriptedStep(text="ok")])

    await run_agent_turn_buffered(
        _ctx(
            [
                ModelMessage(role="system", content="you are helpful"),
                ModelMessage(role="user", content="hello world"),
            ]
        ),
        client=client,
        router=_router(),
    )

    sent = client.calls[0].messages
    assert sent[0].role == "system"
    assert sent[0].content == BASE_SYSTEM_PROMPT
    # The caller-supplied history follows, in order, unchanged.
    assert [(m.role, m.content) for m in sent[1:]] == [
        ("system", "you are helpful"),
        ("user", "hello world"),
    ]


async def test_request_carries_the_router_resolved_tag() -> None:
    """The router-resolved tag is sent as the request model, never hardcoded."""
    client = ScriptedModelClient([ScriptedStep(text="ok")])

    await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="hi")]),
        client=client,
        router=_router(),
    )

    # No override and a benign prompt resolve to the fast tier.
    assert client.calls[0].model == "tag-fast"


async def test_client_is_injected_not_global() -> None:
    """Different injected clients yield different replies for the same input."""
    history = [ModelMessage(role="user", content="echo me")]

    scripted = await run_agent_turn_buffered(
        _ctx(history),
        client=ScriptedModelClient([ScriptedStep(text="scripted reply")]),
        router=_router(),
    )
    echoed = await run_agent_turn_buffered(
        _ctx(history), client=EchoModelClient(), router=_router()
    )

    assert scripted.text == "scripted reply"
    assert echoed.text == "echo me"


async def test_tool_calls_are_a_documented_seam_not_dispatched() -> None:
    """A tool-only turn yields no assistant text and completes without raising.

    This slice implements a single streaming model step. The multi-step
    tool-dispatch loop (agent-loop.md section 8) is a documented seam, so a turn
    that only emits tool calls produces no assistant text rather than executing
    or surfacing them.
    """
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_1", "rag_search", {"query": "x"})],
                finish_reason="tool_calls",
            )
        ]
    )

    events = await _drain(
        _ctx([ModelMessage(role="user", content="search")]),
        client=client,
        router=_router(),
    )

    assert [e for e in events if isinstance(e, AssistantTextDelta)] == []
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].finish_reason == "tool_calls"


async def test_turn_sends_the_resolved_models_notes() -> None:
    client = ScriptedModelClient([ScriptedStep(text="ok", finish_reason="stop")])
    router = ModelRouter({"fast": "m:1", "quality": "m:1"})
    assembler = PromptAssembler(notes_for=lambda t: "Be terse." if t == "m:1" else None)
    await run_agent_turn_buffered(
        _ctx([ModelMessage(role="user", content="hi")]),
        client=client,
        router=router,
        assembler=assembler,
    )
    assert "## Notes for this model\nBe terse." in client.calls[0].messages[0].content
