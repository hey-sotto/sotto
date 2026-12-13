# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A stock OpenAI SDK client must read a stream that carries sotto.activity events."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import openai

from orchestrator.activity import ActivityCollector
from orchestrator.model.types import (
    ActivityItem,
    ActivityUpdate,
    AgentEvent,
    AssistantTextDelta,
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
