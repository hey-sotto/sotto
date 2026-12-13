# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A stock OpenAI SDK client must read a stream that carries sotto.activity events."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import openai
import pytest

from orchestrator import main
from orchestrator.activity import ActivityCollector
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    ActivityItem,
    ActivityUpdate,
    AgentEvent,
    AssistantTextDelta,
    ModelRequest,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnCompleted,
)
from orchestrator.sse import sse_chat_stream

REPLY = "The answer is forty two."


async def _events() -> AsyncIterator[AgentEvent]:
    yield ActivityUpdate(ActivityItem(id="ctx_notes", kind="context", state="done", label="Notes"))
    yield ActivityUpdate(
        ActivityItem(id="tool_0_0", kind="tool", state="running", label="Searching", tool="search")
    )
    yield ActivityUpdate(
        ActivityItem(id="tool_0_0", kind="tool", state="done", label="Searched", tool="search")
    )
    for word in REPLY.split(" "):
        yield AssistantTextDelta(word + " ")
    yield TurnCompleted(finish_reason="stop")


async def test_openai_sdk_streams_reply_intact_with_activity_events() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        body = "".join(
            [
                c
                async for c in sse_chat_stream(
                    _events(),
                    completion_id="chatcmpl-stock",
                    created=1,
                    model="test-model:1b",
                    collector=ActivityCollector(),
                )
            ]
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=body.encode()
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = openai.AsyncOpenAI(
        base_url="http://test/v1", api_key="placeholder", http_client=http_client
    )
    stream = await client.chat.completions.create(
        model="sotto", messages=[{"role": "user", "content": "hi"}], stream=True
    )
    chunks = [c async for c in stream]
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text == REPLY + " "
    stops = [c for c in chunks if c.choices and c.choices[0].finish_reason == "stop"]
    assert len(stops) == 1
    await http_client.aclose()


class _Dispatcher:
    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: object = None,
    ) -> ToolResult:
        return ToolResult(status="ok", output={"level": 80})


@pytest.mark.usefixtures("isolated_memory_store")
async def test_openai_sdk_reads_the_real_route_with_a_server_tool_turn(
    isolated_store: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The actual route, with a tool round, reads cleanly through the official SDK."""

    def matcher(request: ModelRequest) -> ScriptedStep:
        if any(m.role == "tool" for m in request.messages):
            return ScriptedStep(text=REPLY)
        if request.tools:
            return ScriptedStep(
                tool_calls=[ToolCall(id="call_0", name="get_battery", arguments={})],
                finish_reason="tool_calls",
            )
        return ScriptedStep(text="Battery check.")

    isolated_store.set_tool_policy("get_battery", "global", None, True)  # type: ignore[attr-defined]
    monkeypatch.setattr(main, "_tool_dispatcher", _Dispatcher())
    monkeypatch.setattr(main, "_audit_log", None)
    model = ScriptedModelClient(matcher=matcher)
    app.dependency_overrides[get_model_client] = lambda: model
    http_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        client = openai.AsyncOpenAI(
            base_url="http://test/v1", api_key="placeholder", http_client=http_client
        )
        stream = await client.chat.completions.create(
            model="sotto", messages=[{"role": "user", "content": "battery?"}], stream=True
        )
        chunks = [c async for c in stream]
    finally:
        app.dependency_overrides.pop(get_model_client, None)
        await http_client.aclose()
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text == REPLY
    stops = [c for c in chunks if c.choices and c.choices[0].finish_reason == "stop"]
    assert len(stops) == 1


@pytest.mark.usefixtures("isolated_memory_store")
async def test_openai_sdk_nonstreamed_ignores_sotto_activity(
    isolated_store: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real route's non-streamed body, with sotto_activity, parses through the SDK."""

    def matcher(request: ModelRequest) -> ScriptedStep:
        if any(m.role == "tool" for m in request.messages):
            return ScriptedStep(text=REPLY)
        if request.tools:
            return ScriptedStep(
                tool_calls=[ToolCall(id="call_0", name="get_battery", arguments={})],
                finish_reason="tool_calls",
            )
        return ScriptedStep(text="Battery check.")

    isolated_store.set_tool_policy("get_battery", "global", None, True)  # type: ignore[attr-defined]
    monkeypatch.setattr(main, "_tool_dispatcher", _Dispatcher())
    monkeypatch.setattr(main, "_audit_log", None)
    model = ScriptedModelClient(matcher=matcher)
    app.dependency_overrides[get_model_client] = lambda: model
    http_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        client = openai.AsyncOpenAI(
            base_url="http://test/v1", api_key="placeholder", http_client=http_client
        )
        completion = await client.chat.completions.create(
            model="sotto", messages=[{"role": "user", "content": "battery?"}]
        )
    finally:
        app.dependency_overrides.pop(get_model_client, None)
        await http_client.aclose()
    assert completion.choices[0].message.content == REPLY
    assert completion.choices[0].finish_reason == "stop"
    extra = completion.model_extra or {}
    assert [i["id"] for i in extra["sotto_activity"]] == ["tool_0_0", "served"]
