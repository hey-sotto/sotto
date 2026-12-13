# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the deterministic ScriptedModelClient used across the test suite.

These assert the event-ordering and tool-call invariants from
docs/specs/agent-loop.md section 3.3, which real backends must also satisfy.
"""

from __future__ import annotations

from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    Completed,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallEmitted,
)


def _request(text: str = "hi") -> ModelRequest:
    return ModelRequest(model="fast", messages=[ModelMessage(role="user", content=text)], tools=[])


async def _drain(client: ScriptedModelClient, request: ModelRequest) -> list:
    return [ev async for ev in client.stream(request)]


async def test_text_only_step_streams_chunked_then_completes() -> None:
    client = ScriptedModelClient([ScriptedStep(text="abcdefghij", chunk_size=4)])

    events = await _drain(client, _request())

    deltas = [e for e in events if isinstance(e, TextDelta)]
    assert [d.text for d in deltas] == ["abcd", "efgh", "ij"]
    assert "".join(d.text for d in deltas) == "abcdefghij"
    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "stop"


async def test_tool_call_step_orders_text_then_calls_then_completed() -> None:
    call = ToolCall(id="call_1", name="rag_search", arguments={"q": "x"})
    client = ScriptedModelClient(
        [ScriptedStep(text="ok", tool_calls=[call], finish_reason="tool_calls", chunk_size=8)]
    )

    events = await _drain(client, _request())

    kinds = [type(e).__name__ for e in events]
    # zero or more TextDelta, then zero or more ToolCallEmitted, then exactly one Completed
    assert kinds == ["TextDelta", "ToolCallEmitted", "Completed"]
    emitted = next(e for e in events if isinstance(e, ToolCallEmitted))
    assert emitted.call == call
    assert events[-1].finish_reason == "tool_calls"


async def test_emitted_tool_call_arguments_are_decoded_dict() -> None:
    call = ToolCall(id="c", name="send_sms", arguments={"to": "+1", "body": "hi"})
    client = ScriptedModelClient([ScriptedStep(tool_calls=[call], finish_reason="tool_calls")])

    events = await _drain(client, _request())

    emitted = next(e for e in events if isinstance(e, ToolCallEmitted))
    assert isinstance(emitted.call.arguments, dict)
    assert emitted.call.arguments == {"to": "+1", "body": "hi"}


async def test_each_call_consumes_the_next_step() -> None:
    client = ScriptedModelClient([ScriptedStep(text="first"), ScriptedStep(text="second")])

    first = await _drain(client, _request())
    second = await _drain(client, _request())

    assert "".join(e.text for e in first if isinstance(e, TextDelta)) == "first"
    assert "".join(e.text for e in second if isinstance(e, TextDelta)) == "second"


async def test_records_requests_for_assertions() -> None:
    client = ScriptedModelClient([ScriptedStep(text="x")])
    req = _request("remember me")

    await _drain(client, req)

    assert client.calls == [req]


async def test_matcher_selects_step_by_request() -> None:
    def matcher(req: ModelRequest) -> ScriptedStep:
        last = req.messages[-1].content or ""
        return ScriptedStep(text="weather!") if "weather" in last else ScriptedStep(text="default")

    client = ScriptedModelClient(matcher=matcher)

    hit = await _drain(client, _request("what is the weather"))
    miss = await _drain(client, _request("hello"))

    assert "".join(e.text for e in hit if isinstance(e, TextDelta)) == "weather!"
    assert "".join(e.text for e in miss if isinstance(e, TextDelta)) == "default"


async def test_health_is_true() -> None:
    assert await ScriptedModelClient([]).health() is True


async def test_scripted_step_thinking_emits_thinking_delta_first() -> None:
    client = ScriptedModelClient(
        [
            ScriptedStep(
                thinking="abcdefghij",
                text="hello",
                tool_calls=[ToolCall(id="c1", name="t", arguments={})],
                finish_reason="tool_calls",
                chunk_size=4,
            )
        ]
    )

    events = await _drain(client, _request())

    kinds = [type(e).__name__ for e in events]
    assert kinds == [
        "ThinkingDelta",
        "ThinkingDelta",
        "ThinkingDelta",
        "TextDelta",
        "TextDelta",
        "ToolCallEmitted",
        "Completed",
    ]
    assert "".join(e.text for e in events if isinstance(e, ThinkingDelta)) == "abcdefghij"
