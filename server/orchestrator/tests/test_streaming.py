# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for SSE token streaming on POST /v1/chat/completions.

Two levels are covered: unit tests of the SSE wire adapter (``orchestrator.sse``)
that assert the exact five-step chunk sequence from docs/specs/api.md section 8.3,
and integration tests through the ASGI app that assert framing, delta accumulation,
the trailing ``[DONE]`` sentinel, usage accounting, and persistence. The model
backend is an in-process deterministic fake (ScriptedModelClient), so the suite
runs with no GPU.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest

from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import AgentEvent, AssistantTextDelta, TurnCompleted
from orchestrator.schemas import Usage
from orchestrator.sse import DONE_SENTINEL, sse_chat_stream
from orchestrator.store import InMemoryChatStore, Message


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _scripted(text: str, *, chunk_size: int = 8, usage: Usage | None = None) -> None:
    """Override the model client with a scripted reply."""
    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
        [ScriptedStep(text=text, chunk_size=chunk_size, usage=usage or Usage())]
    )


@pytest.fixture(autouse=True)
def cleanup_overrides() -> AsyncIterator[None]:
    """Drop any dependency overrides after each test."""
    yield
    app.dependency_overrides.pop(get_model_client, None)


def _parse_sse(body: str) -> list[str]:
    """Return the raw ``data:`` payloads from an SSE body, in order."""
    payloads: list[str] = []
    for block in body.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                payloads.append(line[len("data: ") :])
    return payloads


# --- unit tests of the SSE adapter -----------------------------------------


async def _events(*evs: AgentEvent) -> AsyncIterator[AgentEvent]:
    for ev in evs:
        yield ev


async def test_adapter_emits_five_step_sequence_with_usage() -> None:
    """The adapter yields role, content, terminal, usage, then [DONE]."""
    events = _events(
        AssistantTextDelta("Hello"),
        AssistantTextDelta(" there"),
        TurnCompleted("stop", Usage(prompt_tokens=2, completion_tokens=3, total_tokens=5)),
    )
    chunks = [
        c
        async for c in sse_chat_stream(
            events,
            completion_id="chatcmpl-test",
            created=1751049601,
            model="sotto-fast",
            include_usage=True,
        )
    ]

    # Every event ends with a blank line.
    assert all(c.endswith("\n\n") for c in chunks)
    payloads = _parse_sse("".join(chunks))

    # Role-first chunk: delta carries role, no content, finish_reason null.
    role = json.loads(payloads[0])
    assert role["object"] == "chat.completion.chunk"
    assert role["choices"][0]["delta"] == {"role": "assistant"}
    assert role["choices"][0]["finish_reason"] is None

    # Content chunks concatenate to the full reply.
    content = [json.loads(p)["choices"][0]["delta"]["content"] for p in payloads[1:3]]
    assert "".join(content) == "Hello there"

    # Terminal chunk: empty delta, non-null finish_reason, no later finish_reason.
    terminal = json.loads(payloads[3])
    assert terminal["choices"][0]["delta"] == {}
    assert terminal["choices"][0]["finish_reason"] == "stop"

    # Usage-only chunk: empty choices, populated usage.
    usage = json.loads(payloads[4])
    assert usage["choices"] == []
    assert usage["usage"] == {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}

    # Sentinel is the literal six-character string, last of all.
    assert payloads[-1] == "[DONE]"
    assert chunks[-1] == DONE_SENTINEL


async def test_adapter_omits_usage_chunk_when_not_requested() -> None:
    """Without include_usage there is no usage-only chunk before [DONE]."""
    events = _events(AssistantTextDelta("hi"), TurnCompleted("stop", Usage()))
    payloads = _parse_sse(
        "".join(
            [
                c
                async for c in sse_chat_stream(
                    events,
                    completion_id="chatcmpl-x",
                    created=1,
                    model="m",
                    include_usage=False,
                )
            ]
        )
    )
    # role, content, terminal, [DONE] -- no usage-only chunk.
    assert payloads[-1] == "[DONE]"
    assert all(
        "usage" not in json.loads(p) or json.loads(p)["usage"] is None for p in payloads[:-1]
    )
    assert all(json.loads(p)["choices"] for p in payloads[:-1])


async def test_adapter_calls_on_complete_with_full_text() -> None:
    """on_complete receives the accumulated text, finish reason, and usage."""
    captured: dict[str, object] = {}

    def on_complete(text: str, finish_reason: str, usage: Usage) -> None:
        captured["text"] = text
        captured["finish_reason"] = finish_reason
        captured["usage"] = usage

    events = _events(
        AssistantTextDelta("Hello"),
        AssistantTextDelta(" world"),
        TurnCompleted("stop", Usage(total_tokens=7)),
    )
    async for _ in sse_chat_stream(
        events,
        completion_id="chatcmpl-y",
        created=1,
        model="m",
        include_usage=False,
        on_complete=on_complete,
    ):
        pass

    assert captured["text"] == "Hello world"
    assert captured["finish_reason"] == "stop"
    assert captured["usage"] == Usage(total_tokens=7)


async def test_adapter_closes_event_source_on_early_disconnect() -> None:
    """Closing the stream early tears down the underlying event source."""
    closed = False

    async def tracked() -> AsyncIterator[AgentEvent]:
        nonlocal closed
        try:
            yield AssistantTextDelta("first")
            yield AssistantTextDelta("second")
            yield TurnCompleted("stop", Usage())
        finally:
            closed = True

    completed_called = False

    def on_complete(text: str, finish_reason: str, usage: Usage) -> None:
        nonlocal completed_called
        completed_called = True

    gen = sse_chat_stream(
        tracked(),
        completion_id="chatcmpl-z",
        created=1,
        model="m",
        include_usage=False,
        on_complete=on_complete,
    )
    # Pull the role chunk and the first content chunk, then abandon the stream.
    await gen.__anext__()
    await gen.__anext__()
    await gen.aclose()

    assert closed is True
    # An aborted turn is not "complete", so it must not be persisted.
    assert completed_called is False


async def test_adapter_error_finish_emits_error_event_without_done() -> None:
    """An 'error' finish reason ends the stream per api.md 9.2.

    The backend signals a mid-stream failure as a terminal ``Completed("error")``
    event. The adapter must emit an error-envelope event and close WITHOUT the
    ``[DONE]`` sentinel (absence of the sentinel is the definitive failure
    signal), and it must NOT persist the partial turn.
    """
    completed_called = False

    def on_complete(text: str, finish_reason: str, usage: Usage) -> None:
        nonlocal completed_called
        completed_called = True

    events = _events(
        AssistantTextDelta("partial"),
        TurnCompleted("error", Usage()),
    )
    chunks = [
        c
        async for c in sse_chat_stream(
            events,
            completion_id="chatcmpl-err",
            created=1,
            model="m",
            include_usage=True,
            on_complete=on_complete,
        )
    ]
    payloads = _parse_sse("".join(chunks))

    # No [DONE]: a stream that ends without it is a failed turn.
    assert DONE_SENTINEL not in chunks
    assert "[DONE]" not in payloads

    # The final event is an error envelope (api.md 9.2).
    error = json.loads(payloads[-1])
    assert error["error"]["type"] == "upstream_error"
    assert error["error"]["code"] == "model_backend_unavailable"

    # A failed turn must not emit a terminal chunk with a (forbidden) finish
    # reason, and must not be persisted.
    assert all(
        json.loads(p)["choices"][0]["finish_reason"] is None
        for p in payloads[:-1]
        if json.loads(p).get("choices")
    )
    assert completed_called is False


# --- integration tests through the ASGI app --------------------------------


async def test_stream_true_returns_event_stream(client: httpx.AsyncClient) -> None:
    """stream:true returns text/event-stream and terminates with [DONE]."""
    _scripted("Hello there friend")
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join([chunk async for chunk in response.aiter_text()])

    payloads = _parse_sse(body)
    assert payloads[-1] == "[DONE]"
    assert json.loads(payloads[0])["object"] == "chat.completion.chunk"


async def test_stream_delta_accumulation_matches_nonstreaming(
    client: httpx.AsyncClient,
) -> None:
    """Concatenated stream deltas equal the non-streaming reply for the same input."""
    reply = "The quick brown fox jumps over the lazy dog."
    payload = {
        "model": "sotto-fast",
        "messages": [{"role": "user", "content": "say the sentence"}],
    }

    _scripted(reply, chunk_size=5)
    non_streaming = await client.post("/v1/chat/completions", json={**payload, "stream": False})
    assert non_streaming.status_code == 200
    aggregated = non_streaming.json()["choices"][0]["message"]["content"]

    _scripted(reply, chunk_size=5)
    async with client.stream(
        "POST", "/v1/chat/completions", json={**payload, "stream": True}
    ) as response:
        body = "".join([chunk async for chunk in response.aiter_text()])

    deltas = [
        json.loads(p)["choices"][0]["delta"].get("content", "")
        for p in _parse_sse(body)
        if p != "[DONE]"
    ]
    assert "".join(deltas) == aggregated == reply


async def test_stream_includes_usage_only_when_requested(client: httpx.AsyncClient) -> None:
    """A usage-only chunk appears iff stream_options.include_usage is true."""
    _scripted("hi", usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2))
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "stream_options": {"include_usage": True},
        },
    ) as response:
        body = "".join([chunk async for chunk in response.aiter_text()])

    payloads = _parse_sse(body)
    usage_chunks = [
        json.loads(p) for p in payloads if p != "[DONE]" and json.loads(p)["choices"] == []
    ]
    assert len(usage_chunks) == 1
    assert usage_chunks[0]["usage"]["total_tokens"] == 2


async def test_stream_persists_assistant_message(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The assistant message is written to the store once the stream finishes."""

    class RecordingStore(InMemoryChatStore):
        def __init__(self) -> None:
            super().__init__()
            self.appended: list[Message] = []

        def append_message(self, chat_id: str, message: Message):  # type: ignore[override]
            self.appended.append(message)
            return super().append_message(chat_id, message)

    recording = RecordingStore()
    monkeypatch.setattr("orchestrator.main.store", recording)

    _scripted("a streamed reply")
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    ) as response:
        # Fully drain the stream so completion (and persistence) happens.
        async for _ in response.aiter_text():
            pass

    # The user turn is persisted before generation, the assistant reply after
    # the stream finishes (data-and-rest.md section 6).
    assert [(m.role, m.content) for m in recording.appended] == [
        ("user", "hi"),
        ("assistant", "a streamed reply"),
    ]


async def test_stream_backend_error_persists_only_the_user_turn(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mid-stream backend error ends without [DONE] and persists no assistant reply.

    The user turn is written before generation precisely so an interrupted turn
    still records what the user said (data-and-rest.md section 6); the assistant
    reply is only persisted on a clean completion, so a backend error leaves the
    user message and nothing else.
    """

    class RecordingStore(InMemoryChatStore):
        def __init__(self) -> None:
            super().__init__()
            self.appended: list[Message] = []

        def append_message(self, chat_id: str, message: Message):  # type: ignore[override]
            self.appended.append(message)
            return super().append_message(chat_id, message)

    recording = RecordingStore()
    monkeypatch.setattr("orchestrator.main.store", recording)

    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
        [ScriptedStep(text="partial answer", finish_reason="error")]
    )
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    ) as response:
        assert response.status_code == 200
        body = "".join([chunk async for chunk in response.aiter_text()])

    payloads = _parse_sse(body)
    assert "[DONE]" not in payloads
    assert json.loads(payloads[-1])["error"]["code"] == "model_backend_unavailable"
    assert [(m.role, m.content) for m in recording.appended] == [("user", "hi")]


async def test_non_streaming_response_unchanged(client: httpx.AsyncClient) -> None:
    """stream:false (and absent) still returns the aggregated JSON response."""
    _scripted("aggregated reply")
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "aggregated reply"
    assert body["choices"][0]["finish_reason"] == "stop"
