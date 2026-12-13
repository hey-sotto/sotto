# SPDX-License-Identifier: AGPL-3.0-only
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

from orchestrator.chat_titles import is_title_request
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
            model="sotto-test-model:latest",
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


# --- unit tests of the capture turn artifact (memory.md section 7) ----------


async def test_adapter_emits_capture_artifact_after_terminal_before_done() -> None:
    """A returned capture artifact rides the stream out of band, before [DONE].

    The proposals travel back as a turn artifact on the same SSE stream (memory.md
    section 7). It is not a ``chat.completion.chunk``, so a stock OpenAI client
    ignores it (api.md section 8.4) while the sotto phone reads it; it MUST arrive
    after the terminal chunk and before the ``[DONE]`` sentinel.
    """
    artifact = {"object": "sotto.memory.proposals", "data": [{"content": "A fact."}]}

    async def on_capture(text: str) -> dict[str, object] | None:
        assert text == "Remembered."
        return artifact

    events = _events(AssistantTextDelta("Remembered."), TurnCompleted("stop", Usage()))
    chunks = [
        c
        async for c in sse_chat_stream(
            events,
            completion_id="chatcmpl-cap",
            created=1,
            model="m",
            include_usage=False,
            on_capture=on_capture,
        )
    ]
    payloads = _parse_sse("".join(chunks))

    # The artifact is the last data event before the sentinel and is not a chunk.
    assert payloads[-1] == "[DONE]"
    emitted = json.loads(payloads[-2])
    assert emitted == artifact
    assert emitted["object"] != "chat.completion.chunk"

    # It trails the terminal chunk (the only non-null finish_reason).
    terminal_index = next(
        i
        for i, p in enumerate(payloads)
        if json.loads(p).get("choices") and json.loads(p)["choices"][0]["finish_reason"] is not None
    )
    assert terminal_index < len(payloads) - 2


async def test_adapter_omits_artifact_when_capture_returns_none() -> None:
    """A capture hook that proposes nothing adds no artifact event."""

    async def on_capture(text: str) -> dict[str, object] | None:
        return None

    events = _events(AssistantTextDelta("hi"), TurnCompleted("stop", Usage()))
    payloads = _parse_sse(
        "".join(
            [
                c
                async for c in sse_chat_stream(
                    events,
                    completion_id="chatcmpl-none",
                    created=1,
                    model="m",
                    include_usage=False,
                    on_capture=on_capture,
                )
            ]
        )
    )
    # role, content, terminal, [DONE] -- nothing extra.
    assert payloads[-1] == "[DONE]"
    assert all("sotto.memory" not in p for p in payloads)


async def test_adapter_capture_failure_still_closes_with_done() -> None:
    """A capture hook that raises never suppresses [DONE] (best-effort invariant).

    The proposals are a suggestion; a failure in building them must degrade to no
    artifact, not turn a fully delivered turn into a client-visible failure (the
    absence of [DONE] is the definitive failure signal, api.md section 8.2).
    """

    async def on_capture(text: str) -> dict[str, object] | None:
        raise RuntimeError("capture blew up")

    events = _events(AssistantTextDelta("hi"), TurnCompleted("stop", Usage()))
    chunks = [
        c
        async for c in sse_chat_stream(
            events,
            completion_id="chatcmpl-boom",
            created=1,
            model="m",
            include_usage=False,
            on_capture=on_capture,
        )
    ]
    assert chunks[-1] == DONE_SENTINEL
    assert all("sotto.memory" not in c for c in chunks)


async def test_adapter_capture_artifact_follows_the_usage_only_chunk() -> None:
    """The artifact trails the usage-only chunk too, still just before [DONE]."""
    artifact = {"object": "sotto.memory.proposals", "data": []}

    async def on_capture(text: str) -> dict[str, object] | None:
        return artifact

    events = _events(AssistantTextDelta("hi"), TurnCompleted("stop", Usage(total_tokens=3)))
    payloads = _parse_sse(
        "".join(
            [
                c
                async for c in sse_chat_stream(
                    events,
                    completion_id="chatcmpl-uc",
                    created=1,
                    model="m",
                    include_usage=True,
                    on_capture=on_capture,
                )
            ]
        )
    )
    assert payloads[-1] == "[DONE]"
    assert json.loads(payloads[-2]) == artifact
    # The usage-only chunk (empty choices) precedes the artifact, which precedes [DONE].
    usage_index = next(i for i, p in enumerate(payloads) if json.loads(p).get("choices") == [])
    assert usage_index < len(payloads) - 2


async def test_adapter_does_not_capture_on_error_finish() -> None:
    """A failed turn is never summarized; the capture hook is not called."""
    called = False

    async def on_capture(text: str) -> dict[str, object] | None:
        nonlocal called
        called = True
        return {"object": "sotto.memory.proposals", "data": []}

    events = _events(AssistantTextDelta("partial"), TurnCompleted("error", Usage()))
    chunks = [
        c
        async for c in sse_chat_stream(
            events,
            completion_id="chatcmpl-err2",
            created=1,
            model="m",
            include_usage=False,
            on_capture=on_capture,
        )
    ]
    assert called is False
    assert DONE_SENTINEL not in chunks
    assert all("sotto.memory" not in c for c in chunks)


# --- integration tests through the ASGI app --------------------------------


async def test_stream_true_returns_event_stream(client: httpx.AsyncClient) -> None:
    """stream:true returns text/event-stream and terminates with [DONE]."""
    _scripted("Hello there friend")
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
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


async def test_every_chunk_names_the_served_tag(client: httpx.AsyncClient) -> None:
    """Every streamed chunk reports the selected model's tag, never the alias."""
    _scripted("Hello there friend", chunk_size=4)
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "stream_options": {"include_usage": True},
        },
    ) as response:
        assert response.status_code == 200
        body = "".join([chunk async for chunk in response.aiter_text()])

    chunks = [json.loads(p) for p in _parse_sse(body) if p != "[DONE]"]
    assert len(chunks) > 2
    assert all(chunk["model"] == "sotto-test-model:latest" for chunk in chunks)


async def test_stream_delta_accumulation_matches_nonstreaming(
    client: httpx.AsyncClient,
) -> None:
    """Concatenated stream deltas equal the non-streaming reply for the same input."""
    reply = "The quick brown fox jumps over the lazy dog."
    payload = {
        "model": "sotto",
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
            "model": "sotto",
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
            "model": "sotto",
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
            "model": "sotto",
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
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "aggregated reply"
    assert body["choices"][0]["finish_reason"] == "stop"


# --- capture wiring through the ASGI app (memory.md section 7) --------------


def _capture_backend(reply: str, proposals_json: str) -> ScriptedModelClient:
    """A backend that replies to the chat turn and extracts memories on the second call.

    The capture step reuses the same injected client, so a matcher routes by the
    extractor system prompt: the memory-capture request carries it, the chat turn
    does not (memory_capture.build_capture_prompt).
    """

    def route(request):  # type: ignore[no-untyped-def]
        system = request.messages[0].content if request.messages else ""
        if system and "extract durable memories" in system:
            return ScriptedStep(text=proposals_json)
        return ScriptedStep(text=reply)

    return ScriptedModelClient(matcher=route)


async def test_stream_emits_capture_artifact_when_project_enables_it(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With auto_capture on for the project, a finished stream carries proposals.

    The turn completes, capture summarizes the finished history, and the proposals
    ride the same SSE stream as an out-of-band ``sotto.memory.proposals`` artifact
    that the phone confirms and POSTs back to ``/v1/memories`` (memory.md section 7).
    Enabled via the per-project override so no process env is needed.
    """
    from orchestrator.memory_policy import MemoryOverrides
    from orchestrator.sql_store import build_store

    app_store = build_store("memory")
    project = app_store.create_project(
        "Capturing", memory_overrides=MemoryOverrides(auto_capture=True)
    )
    monkeypatch.setattr("orchestrator.main.store", app_store)

    backend = _capture_backend(
        "Noted.",
        '[{"content": "Prefers metric units and 24-hour time.", "scope": "global"}]',
    )
    app.dependency_overrides[get_model_client] = lambda: backend
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"X-Sotto-Project-Id": project.id},
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "I like metric and 24-hour time."}],
            "stream": True,
        },
    ) as response:
        assert response.status_code == 200
        body = "".join([chunk async for chunk in response.aiter_text()])

    payloads = _parse_sse(body)
    assert payloads[-1] == "[DONE]"
    artifacts = [
        json.loads(p)
        for p in payloads
        if p != "[DONE]" and json.loads(p).get("object") == "sotto.memory.proposals"
    ]
    assert len(artifacts) == 1
    # The reply, the capture extraction, and the new chat's title (#396) all ran on
    # the one served model, in that order.
    assert [call.model for call in backend.calls] == [
        "sotto-test-model:latest",
        "sotto-test-model:latest",
        "sotto-test-model:latest",
    ]
    assert is_title_request(backend.calls[-1])
    assert artifacts[0]["data"] == [
        {
            "content": "Prefers metric units and 24-hour time.",
            "scope": "global",
            "project_id": None,
            "source": "assistant",
            "rationale": "",
        }
    ]


async def test_stream_has_no_capture_artifact_by_default(
    client: httpx.AsyncClient,
) -> None:
    """With capture off (the default), the stream carries no proposals artifact."""
    app.dependency_overrides[get_model_client] = lambda: _capture_backend(
        "Noted.", '[{"content": "should never be proposed", "scope": "global"}]'
    )
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    ) as response:
        assert response.status_code == 200
        body = "".join([chunk async for chunk in response.aiter_text()])

    assert "[DONE]" in _parse_sse(body)
    assert "sotto.memory.proposals" not in body


async def test_non_streaming_never_captures_even_when_enabled(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The non-streamed path has no out-of-band channel, so capture never runs.

    Capture delivers through the SSE stream (memory.md section 7); the aggregated
    JSON response carries no artifact and, since capture is not wired there, the
    extraction model call is never made even with auto_capture on for the project.
    """
    from orchestrator.memory_policy import MemoryOverrides
    from orchestrator.sql_store import build_store

    app_store = build_store("memory")
    project = app_store.create_project(
        "Capturing", memory_overrides=MemoryOverrides(auto_capture=True)
    )
    monkeypatch.setattr("orchestrator.main.store", app_store)

    backend = _capture_backend("Noted.", '[{"content": "never proposed", "scope": "global"}]')
    app.dependency_overrides[get_model_client] = lambda: backend
    try:
        response = await client.post(
            "/v1/chat/completions",
            headers={"X-Sotto-Project-Id": project.id},
            json={
                "model": "sotto",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
            },
        )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert "sotto.memory" not in json.dumps(body)
    # Only the chat turn (and the new chat's title, #396) hit the backend: capture
    # did not run on this path.
    assert len([call for call in backend.calls if not is_title_request(call)]) == 1


async def test_activity_events_sit_between_role_chunk_and_terminal_chunk() -> None:
    """Activity events frame as sotto.activity data events between role and terminal."""
    from orchestrator.activity import ActivityCollector
    from orchestrator.model.types import ActivityItem, ActivityUpdate

    running = ActivityItem(id="tool_0_0", kind="tool", state="running", label="Search")
    done = ActivityItem(id="tool_0_0", kind="tool", state="done", label="Search")

    async def events() -> AsyncIterator[AgentEvent]:
        yield ActivityUpdate(running)
        yield AssistantTextDelta("Hi")
        yield ActivityUpdate(done)
        yield TurnCompleted(finish_reason="stop")

    collector = ActivityCollector()
    body = "".join(
        [
            c
            async for c in sse_chat_stream(
                events(),
                completion_id="chatcmpl-a",
                created=1,
                model="m",
                collector=collector,
            )
        ]
    )
    payloads = _parse_sse(body)
    assert payloads[-1] == "[DONE]"
    objs = [json.loads(p) for p in payloads[:-1]]
    assert objs[0]["choices"][0]["delta"] == {"role": "assistant"}
    assert [o["object"] for o in objs] == [
        "chat.completion.chunk",
        "sotto.activity",
        "chat.completion.chunk",
        "sotto.activity",
        "chat.completion.chunk",
    ]
    assert [o["item"]["state"] for o in objs if o["object"] == "sotto.activity"] == [
        "running",
        "done",
    ]
    chunks = [o for o in objs if o["object"] == "chat.completion.chunk"]
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert [o for o in chunks if o["choices"][0]["finish_reason"]] == [chunks[-1]]
    assert [i.state for i in collector.settled(now=0.0)] == ["done"]


async def test_activity_event_does_not_delay_a_following_content_chunk() -> None:
    """A content chunk after an activity event arrives after one await, no timer."""
    from orchestrator.model.types import ActivityItem, ActivityUpdate

    async def events() -> AsyncIterator[AgentEvent]:
        yield ActivityUpdate(ActivityItem(id="a", kind="context", state="done", label="L"))
        yield AssistantTextDelta("first")
        yield TurnCompleted(finish_reason="stop")

    stream = sse_chat_stream(events(), completion_id="c", created=1, model="m")
    await anext(stream)  # role
    activity = await anext(stream)
    assert "sotto.activity" in activity
    content = await anext(stream)
    assert json.loads(content[len("data: ") :])["choices"][0]["delta"] == {"content": "first"}
    await stream.aclose()
