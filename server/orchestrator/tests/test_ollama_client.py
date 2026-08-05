# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for OllamaModelClient SSE normalization.

The adapter is exercised with a mocked httpx transport so no live Ollama or GPU
is needed. These assert the mapping rules in docs/specs/agent-loop.md section 4.1.
"""

from __future__ import annotations

import httpx
import pytest

from orchestrator.model.backends.ollama import (
    ModelBackendError,
    OllamaModelClient,
    _is_resident,
)
from orchestrator.model.types import (
    Completed,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ToolCallEmitted,
)


def _management_client(resident: list[dict[str, object]]) -> OllamaModelClient:
    """An OllamaModelClient whose /api/generate is accepted and /api/ps returns [resident]."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"response": "", "done": True})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": resident})
        raise AssertionError(f"unexpected path {request.url.path}")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    return OllamaModelClient(base_url="http://test", http_client=http)


def _client_with_sse(sse: str) -> OllamaModelClient:
    """Build an OllamaModelClient whose POST returns the given SSE body."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )

    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, base_url="http://test")
    return OllamaModelClient(base_url="http://test", http_client=http)


def _request() -> ModelRequest:
    return ModelRequest(
        model="gemma4:26b",
        messages=[ModelMessage(role="user", content="hi")],
        tools=[],
    )


async def test_streams_content_then_completes_with_usage() -> None:
    sse = (
        'data: {"choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"Pa"},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"ris."},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        'data: {"choices":[],"usage":'
        '{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text == "Paris."
    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "stop"
    assert events[-1].usage.total_tokens == 7


async def test_accumulates_fragmented_tool_call_arguments() -> None:
    sse = (
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1",'
        '"type":"function","function":{"name":"send_sms","arguments":""}}]},'
        '"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
        '"function":{"arguments":"{\\"to\\":\\"+1555"}}]},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
        '"function":{"arguments":"1234\\",\\"body\\":\\"hi\\"}"}}]},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        'data: {"choices":[],"usage":'
        '{"prompt_tokens":3,"completion_tokens":4,"total_tokens":7}}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    emitted = [e for e in events if isinstance(e, ToolCallEmitted)]
    assert len(emitted) == 1
    assert emitted[0].call.id == "call_1"
    assert emitted[0].call.name == "send_sms"
    assert emitted[0].call.arguments == {"to": "+15551234", "body": "hi"}
    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "tool_calls"
    # ordering: every TextDelta precedes every ToolCallEmitted precedes the single Completed
    kinds = [type(e).__name__ for e in events]
    assert kinds.count("Completed") == 1
    assert kinds[-1] == "Completed"


async def test_request_body_uses_request_model_and_streams() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured.update(json.loads(request.content))
        sse = (
            'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        )
        return httpx.Response(200, content=sse.encode())

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaModelClient(base_url="http://test", http_client=http)

    _ = [ev async for ev in client.stream(_request())]

    assert captured["model"] == "gemma4:26b"
    assert captured["stream"] is True
    assert captured["messages"][0] == {"role": "user", "content": "hi"}


async def test_health_true_when_models_endpoint_ok() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": []})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaModelClient(base_url="http://test", http_client=http)

    assert await client.health() is True


async def test_health_false_on_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaModelClient(base_url="http://test", http_client=http)

    assert await client.health() is False


async def test_non_2xx_yields_completed_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "model loading"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaModelClient(base_url="http://test", http_client=http)

    events = [ev async for ev in client.stream(_request())]

    assert len(events) == 1
    assert isinstance(events[0], Completed)
    assert events[0].finish_reason == "error"


async def test_malformed_json_line_yields_completed_error() -> None:
    client = _client_with_sse("data: {not valid json}\n\n")

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_multiple_tool_calls_emitted_in_index_order() -> None:
    sse = (
        'data: {"choices":[{"index":0,"delta":{"tool_calls":['
        '{"index":0,"id":"a","type":"function","function":{"name":"one","arguments":"{}"}},'
        '{"index":1,"id":"b","type":"function","function":{"name":"two","arguments":"{}"}}'
        ']},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    emitted = [e for e in events if isinstance(e, ToolCallEmitted)]
    assert [e.call.name for e in emitted] == ["one", "two"]
    assert [e.call.id for e in emitted] == ["a", "b"]


async def test_content_then_tool_call_ordering_in_one_turn() -> None:
    sse = (
        'data: {"choices":[{"index":0,"delta":{"content":"working"},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1",'
        '"type":"function","function":{"name":"go","arguments":"{}"}}]},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    kinds = [type(e).__name__ for e in events]
    assert kinds == ["TextDelta", "ToolCallEmitted", "Completed"]


async def test_missing_tool_call_id_yields_completed_error() -> None:
    sse = (
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
        '"function":{"name":"go","arguments":"{}"}}]},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_unknown_finish_reason_normalized_to_error() -> None:
    sse = (
        'data: {"choices":[{"index":0,"delta":{"content":"hi"},'
        '"finish_reason":"content_filter"}]}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    assert events[-1].finish_reason == "error"


async def test_owned_client_is_closed_by_context_manager() -> None:
    client = OllamaModelClient(base_url="http://127.0.0.1:1")  # no injected client -> owns one
    async with client:
        assert client._owns_client is True
    assert client._client.is_closed is True


async def test_owned_client_uses_generous_read_timeout() -> None:
    """A self-owned transport must not keep httpx's 5s default read timeout.

    A real generation or a cold model load routinely runs longer than 5s; with
    the default the stream would abort as Completed("error"). The live gpu suite
    catches this end to end, this guards it in the default cloud suite.
    """
    client = OllamaModelClient(base_url="http://127.0.0.1:1")  # owns its transport
    async with client:
        read_timeout = client._client.timeout.read
    assert read_timeout is not None
    assert read_timeout >= 60


async def test_base_url_path_prefix_is_preserved() -> None:
    """A base URL with a path prefix (an observable proxy) survives on requests.

    httpx drops a base-URL path when the request path is absolute, so the client
    composes the full URL itself. Without this, a gateway prefix like
    ``/api/proxy`` would be lost and the request would 404.
    """
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = OllamaModelClient(base_url="http://gw:3000/api/proxy", http_client=http)

    _ = [ev async for ev in client.stream(_request())]

    assert seen["url"] == "http://gw:3000/api/proxy/v1/chat/completions"


async def test_api_key_is_sent_as_bearer_header() -> None:
    """When an api_key is set, the owned client sends Authorization: Bearer."""
    client = OllamaModelClient(base_url="http://gw:3000/api/proxy", api_key="oa-secret")
    async with client:
        assert client._client.headers.get("authorization") == "Bearer oa-secret"


async def test_clean_eof_without_terminal_is_error_not_stop() -> None:
    """A stream that ends without [DONE] or a finish_reason was truncated.

    Defaulting to Completed("stop") would mask the failure; the consumer must see
    an error so the non-streamed path can return 502 (agent-loop.md section 3.3).
    """
    sse = 'data: {"choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_pending_tool_fragments_without_finish_reason_is_error() -> None:
    """Tool-call fragments never closed by a finish_reason are an error, not dropped."""
    sse = (
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1",'
        '"type":"function","function":{"name":"go","arguments":"{}"}}]},"finish_reason":null}]}\n\n'
        "data: [DONE]\n\n"
    )
    client = _client_with_sse(sse)

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"
    assert not any(isinstance(e, ToolCallEmitted) for e in events)


async def test_pin_succeeds_when_model_becomes_resident() -> None:
    """A pin that leaves the model in /api/ps returns cleanly."""
    client = _management_client([{"name": "gemma4:26b", "size_vram": 1, "expires_at": None}])

    await client.pin("gemma4:26b")  # no raise


async def test_pin_raises_when_model_not_resident() -> None:
    """A 200 from /api/generate that does not leave the model resident is a failed pin.

    This is the phantom "active but not loaded" case: an -mlx tag Ollama cannot serve
    answers the empty generate without loading. The pin must fail so the caller does not
    persist it as the active model.
    """
    # A different model is resident, exactly the observed state (gemma4:26b loaded while
    # gemma4:26b-mlx was pinned).
    client = _management_client([{"name": "gemma4:26b", "size_vram": 1, "expires_at": None}])

    with pytest.raises(ModelBackendError, match="did not become resident"):
        await client.pin("gemma4:26b-mlx")


def test_is_resident_exact_and_latest_tolerant() -> None:
    loaded = [{"name": "gemma4:26b"}, {"name": "bge-m3:latest"}]
    assert _is_resident("gemma4:26b", loaded)
    assert _is_resident("bge-m3", loaded)  # implicit :latest
    assert _is_resident("bge-m3:latest", loaded)


def test_is_resident_is_not_a_prefix_match() -> None:
    # gemma4:26b-mlx must not read as resident just because gemma4:26b is loaded.
    assert not _is_resident("gemma4:26b-mlx", [{"name": "gemma4:26b"}])
    assert not _is_resident("gemma4:26b", [{"name": "gemma4:26b-mlx"}])
