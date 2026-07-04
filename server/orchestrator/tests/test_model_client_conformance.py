# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Cross-implementation conformance for ModelClient (docs/specs/agent-loop.md 11).

Every ModelClient, the scripted fake and the real Ollama adapter alike, must
honor the same event-ordering and tool-call invariants from section 3.3. This
parametrized suite asserts them on both so the fake cannot drift from the real
backend.
"""

from __future__ import annotations

import httpx
import pytest

from orchestrator.model.backends.ollama import OllamaModelClient
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    Completed,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ToolCall,
    ToolCallEmitted,
)

_TOOL_SSE = (
    'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":null}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1",'
    '"type":"function","function":{"name":"go","arguments":"{\\"x\\":1}"}}]},'
    '"finish_reason":null}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
    "data: [DONE]\n\n"
)


def _ollama_tool_client() -> OllamaModelClient:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_TOOL_SSE.encode())

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    return OllamaModelClient(base_url="http://test", http_client=http)


def _scripted_tool_client() -> ScriptedModelClient:
    return ScriptedModelClient(
        [
            ScriptedStep(
                text="ok",
                tool_calls=[ToolCall(id="call_1", name="go", arguments={"x": 1})],
                finish_reason="tool_calls",
            )
        ]
    )


# Each factory returns a fresh client that yields one text delta, one tool call,
# and a tool_calls completion, so both implementations are judged identically.
_FACTORIES = [
    pytest.param(_scripted_tool_client, id="scripted"),
    pytest.param(_ollama_tool_client, id="ollama"),
]


@pytest.mark.parametrize("make_client", _FACTORIES)
async def test_event_ordering_text_then_calls_then_one_completed(make_client) -> None:
    client = make_client()
    request = ModelRequest(model="m", messages=[ModelMessage(role="user", content="hi")], tools=[])

    events = [ev async for ev in client.stream(request)]

    last_text = max((i for i, e in enumerate(events) if isinstance(e, TextDelta)), default=-1)
    first_call = min(
        (i for i, e in enumerate(events) if isinstance(e, ToolCallEmitted)), default=len(events)
    )
    completed_positions = [i for i, e in enumerate(events) if isinstance(e, Completed)]

    assert last_text < first_call, "every TextDelta must precede every ToolCallEmitted"
    assert completed_positions == [len(events) - 1], "exactly one Completed, and it is last"


@pytest.mark.parametrize("make_client", _FACTORIES)
async def test_tool_calls_finish_implies_decoded_call(make_client) -> None:
    client = make_client()
    request = ModelRequest(model="m", messages=[ModelMessage(role="user", content="hi")], tools=[])

    events = [ev async for ev in client.stream(request)]

    emitted = [e for e in events if isinstance(e, ToolCallEmitted)]
    assert events[-1].finish_reason == "tool_calls"
    assert len(emitted) >= 1, "finish_reason tool_calls requires at least one ToolCallEmitted"
    assert emitted[0].call.arguments == {"x": 1}
    assert isinstance(emitted[0].call.arguments, dict)
