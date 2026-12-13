# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for OllamaModelClient native /api/chat normalization.

The adapter is exercised with a mocked httpx transport so no live Ollama or GPU
is needed. These assert the mapping rules in docs/specs/agent-loop.md section 4.1
against Ollama's native ``/api/chat`` NDJSON stream (the path the client uses so
it can send ``think: false``; see docs/benchmarks/model-tiers.md).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest

from orchestrator.model.backends.ollama import (
    ModelBackendError,
    OllamaModelClient,
    is_resident,
)
from orchestrator.model.types import (
    Completed,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ThinkingDelta,
    ToolCallEmitted,
)

# A minimal well-formed native terminal chunk, for handlers that only need to end cleanly.
_DONE_CHUNK = b'{"message":{"content":""},"done":true,"done_reason":"stop"}\n'


def _management_client(
    resident: list[dict[str, object]], installed: list[dict[str, object]] | None = None
) -> OllamaModelClient:
    """An OllamaModelClient whose /api/generate is accepted, /api/ps returns [resident],
    and /api/tags returns [installed] (empty by default)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"response": "", "done": True})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": resident})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": installed or []})
        raise AssertionError(f"unexpected path {request.url.path}")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    return OllamaModelClient(base_url="http://test", http_client=http)


def _client_with_ndjson(*lines: str) -> OllamaModelClient:
    """Build an OllamaModelClient whose POST /api/chat returns these NDJSON lines."""
    body = "".join(line + "\n" for line in lines).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/api/chat")
        return httpx.Response(200, content=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    return OllamaModelClient(base_url="http://test", http_client=http)


def _request() -> ModelRequest:
    return ModelRequest(
        model="gemma4:26b",
        messages=[ModelMessage(role="user", content="hi")],
        tools=[],
    )


async def test_streams_content_then_completes_with_usage() -> None:
    client = _client_with_ndjson(
        '{"message":{"role":"assistant","content":"Pa"},"done":false}',
        '{"message":{"role":"assistant","content":"ris."},"done":false}',
        '{"message":{"role":"assistant","content":""},"done":true,"done_reason":"stop",'
        '"prompt_eval_count":5,"eval_count":2}',
    )

    events = [ev async for ev in client.stream(_request())]

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text == "Paris."
    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "stop"
    assert events[-1].usage.total_tokens == 7


async def test_assembles_a_whole_tool_call() -> None:
    """Native tool calls arrive whole, arguments already an object (no reassembly)."""
    client = _client_with_ndjson(
        '{"message":{"role":"assistant","content":"","tool_calls":[{"id":"call_1",'
        '"function":{"name":"send_sms","arguments":{"to":"+15551234","body":"hi"}}}]},"done":false}',
        '{"message":{"role":"assistant","content":""},"done":true,"done_reason":"stop",'
        '"prompt_eval_count":3,"eval_count":4}',
    )

    events = [ev async for ev in client.stream(_request())]

    emitted = [e for e in events if isinstance(e, ToolCallEmitted)]
    assert len(emitted) == 1
    assert emitted[0].call.id == "call_1"
    assert emitted[0].call.name == "send_sms"
    assert emitted[0].call.arguments == {"to": "+15551234", "body": "hi"}
    assert isinstance(events[-1], Completed)
    # A tool-call turn is tool_calls even though native reports done_reason "stop".
    assert events[-1].finish_reason == "tool_calls"
    kinds = [type(e).__name__ for e in events]
    assert kinds.count("Completed") == 1
    assert kinds[-1] == "Completed"


async def test_request_body_uses_native_chat_shape() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/api/chat")
        captured.update(json.loads(request.content))
        return httpx.Response(200, content=_DONE_CHUNK)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaModelClient(base_url="http://test", http_client=http)

    _ = [ev async for ev in client.stream(_request())]

    assert captured["model"] == "gemma4:26b"
    assert captured["stream"] is True
    # The whole point of the native path: thinking is off so content is the first token.
    assert captured["think"] is False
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


async def test_error_chunk_yields_completed_error() -> None:
    """Ollama reports a mid-stream failure as an ``error`` field, not an HTTP status."""
    client = _client_with_ndjson('{"error":"model runner has crashed"}')

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_malformed_json_line_yields_completed_error() -> None:
    client = _client_with_ndjson("{not valid json}")

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_multiple_tool_calls_emitted_in_order() -> None:
    client = _client_with_ndjson(
        '{"message":{"role":"assistant","content":"","tool_calls":['
        '{"id":"a","function":{"name":"one","arguments":{}}},'
        '{"id":"b","function":{"name":"two","arguments":{}}}]},"done":false}',
        '{"message":{"content":""},"done":true,"done_reason":"stop"}',
    )

    events = [ev async for ev in client.stream(_request())]

    emitted = [e for e in events if isinstance(e, ToolCallEmitted)]
    assert [e.call.name for e in emitted] == ["one", "two"]
    assert [e.call.id for e in emitted] == ["a", "b"]


async def test_content_then_tool_call_ordering_in_one_turn() -> None:
    client = _client_with_ndjson(
        '{"message":{"content":"working"},"done":false}',
        '{"message":{"content":"","tool_calls":[{"id":"c1",'
        '"function":{"name":"go","arguments":{}}}]},"done":false}',
        '{"message":{"content":""},"done":true,"done_reason":"stop"}',
    )

    events = [ev async for ev in client.stream(_request())]

    kinds = [type(e).__name__ for e in events]
    assert kinds == ["TextDelta", "ToolCallEmitted", "Completed"]


async def test_missing_tool_call_name_yields_completed_error() -> None:
    client = _client_with_ndjson(
        '{"message":{"content":"","tool_calls":[{"id":"x","function":{"arguments":{}}}]},"done":false}',
        '{"message":{"content":""},"done":true,"done_reason":"stop"}',
    )

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_non_object_tool_call_arguments_yield_completed_error() -> None:
    """Native arguments are a JSON object; a stringified value is a malformed call."""
    client = _client_with_ndjson(
        '{"message":{"content":"","tool_calls":[{"id":"x",'
        '"function":{"name":"go","arguments":"oops"}}]},"done":false}',
        '{"message":{"content":""},"done":true,"done_reason":"stop"}',
    )

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "error"


async def test_tool_call_id_is_synthesized_when_absent() -> None:
    """Native usually supplies an id; when it does not the client mints a stable one."""
    client = _client_with_ndjson(
        '{"message":{"content":"","tool_calls":[{"function":{"name":"go","arguments":{}}}]},"done":false}',
        '{"message":{"content":""},"done":true,"done_reason":"stop"}',
    )

    events = [ev async for ev in client.stream(_request())]

    emitted = [e for e in events if isinstance(e, ToolCallEmitted)]
    assert len(emitted) == 1
    assert emitted[0].call.id == "call_0"
    assert emitted[0].call.name == "go"


async def test_length_done_reason_maps_to_length() -> None:
    client = _client_with_ndjson(
        '{"message":{"content":"hi"},"done":false}',
        '{"message":{"content":""},"done":true,"done_reason":"length",'
        '"prompt_eval_count":1,"eval_count":1}',
    )

    events = [ev async for ev in client.stream(_request())]

    assert events[-1].finish_reason == "length"


async def test_unknown_done_reason_is_error_not_stop() -> None:
    client = _client_with_ndjson(
        '{"message":{"content":"hi"},"done":true,"done_reason":"content_filter"}',
    )

    events = [ev async for ev in client.stream(_request())]

    assert events[-1].finish_reason == "error"


async def test_missing_done_reason_maps_to_stop() -> None:
    # A `done: true` chunk that omits done_reason is a clean completion, not a
    # failure: genuine mid-stream errors arrive via the native `error` field, so an
    # absent reason must not abort the turn (a build that omits it would otherwise
    # fail every normal completion). A non-null unrecognized reason still errors.
    client = _client_with_ndjson(
        '{"message":{"content":"hi"},"done":true}',
    )

    events = [ev async for ev in client.stream(_request())]

    assert events[-1].finish_reason == "stop"


async def test_clean_eof_without_done_is_error_not_stop() -> None:
    """A stream that ends without a ``done: true`` chunk was truncated.

    Defaulting to Completed("stop") would mask the failure; the consumer must see
    an error so the non-streamed path can return 502 (agent-loop.md section 3.3).
    """
    client = _client_with_ndjson('{"message":{"content":"hi"},"done":false}')

    events = [ev async for ev in client.stream(_request())]

    assert isinstance(events[-1], Completed)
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
    """A base URL with a path prefix (an observability proxy) survives on requests.

    httpx drops a base-URL path when the request path is absolute, so the client
    composes the full URL itself. Without this, a gateway prefix like
    ``/api/proxy`` would be lost and the request would 404.
    """
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, content=_DONE_CHUNK)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = OllamaModelClient(base_url="http://gw:3000/api/proxy", http_client=http)

    _ = [ev async for ev in client.stream(_request())]

    assert seen["url"] == "http://gw:3000/api/proxy/api/chat"


async def test_api_key_is_sent_as_bearer_header() -> None:
    """When an api_key is set, the owned client sends Authorization: Bearer."""
    client = OllamaModelClient(base_url="http://gw:3000/api/proxy", api_key="oa-secret")
    async with client:
        assert client._client.headers.get("authorization") == "Bearer oa-secret"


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
    assert is_resident("gemma4:26b", loaded)
    assert is_resident("bge-m3", loaded)  # implicit :latest
    assert is_resident("bge-m3:latest", loaded)


def test_is_resident_is_not_a_prefix_match() -> None:
    # gemma4:26b-mlx must not read as resident just because gemma4:26b is loaded.
    assert not is_resident("gemma4:26b-mlx", [{"name": "gemma4:26b"}])
    assert not is_resident("gemma4:26b", [{"name": "gemma4:26b-mlx"}])


def test_is_resident_counts_an_alias_with_the_same_digest() -> None:
    # Ollama lists the runner under the tag that loaded it; the alias shares its weights.
    loaded = [{"name": "gemma4:26b", "digest": "sha256:same"}]
    assert is_resident("gemma4:latest", loaded, "sha256:same")


def test_is_resident_does_not_count_a_similar_name_with_another_digest() -> None:
    loaded = [{"name": "gemma4:26b-mlx", "digest": "sha256:mlx"}]
    assert not is_resident("gemma4:26b", loaded, "sha256:gguf")


def test_is_resident_ignores_digests_when_the_requested_one_is_unknown() -> None:
    assert not is_resident("gemma4:26b", [{"name": "other:1b", "digest": None}], None)


async def test_pin_accepts_an_alias_of_weights_already_resident() -> None:
    """Pinning a second tag for loaded weights succeeds though /api/ps names the first."""
    client = _management_client(
        [{"name": "gemma4:26b", "size_vram": 1, "expires_at": None, "digest": "sha256:same"}],
        installed=[
            {"name": "gemma4:26b", "digest": "sha256:same"},
            {"name": "gemma4:latest", "digest": "sha256:same"},
        ],
    )

    await client.pin("gemma4:latest")  # no raise


async def test_pin_rejects_a_similar_name_with_another_digest() -> None:
    """A resident `-mlx` sibling with different weights never satisfies the pin."""
    client = _management_client(
        [{"name": "gemma4:26b-mlx", "size_vram": 1, "expires_at": None, "digest": "sha256:mlx"}],
        installed=[
            {"name": "gemma4:26b", "digest": "sha256:gguf"},
            {"name": "gemma4:26b-mlx", "digest": "sha256:mlx"},
        ],
    )

    with pytest.raises(ModelBackendError, match="did not become resident"):
        await client.pin("gemma4:26b")


async def test_digest_of_treats_an_empty_digest_as_unknown() -> None:
    client = _management_client([], installed=[{"name": "gemma4:26b", "digest": ""}])
    assert await client.digest_of("gemma4:26b") is None


def _final_chunk(prompt_eval_count: int, prompt_eval_seconds: float) -> str:
    """A terminal native chunk reporting a prefill of the given size and duration."""
    return json.dumps(
        {
            "message": {"role": "assistant", "content": ""},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": prompt_eval_count,
            "prompt_eval_duration": int(prompt_eval_seconds * 1e9),
            "eval_count": 1,
        }
    )


async def _drain(client: OllamaModelClient) -> None:
    async for _event in client.stream(_request()):
        pass


def _cold_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "cold prompt" in r.getMessage()
    ]


async def test_a_long_slow_prefill_logs_one_cold_turn_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """1,600 tokens that took 20 s to read is a cold turn, logged with its numbers."""
    client = _client_with_ndjson(_final_chunk(1600, 20.0))
    with caplog.at_level(logging.WARNING):
        await _drain(client)
    warnings = _cold_warnings(caplog)
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "1600" in message and "20.0" in message and "gemma4:26b" in message


async def test_a_warm_prefill_of_the_same_prompt_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The MLX runner reports the full prompt as prompt_eval_count even on a cache hit,
    so a fast read of 1,600 tokens is a warm turn and stays quiet."""
    client = _client_with_ndjson(_final_chunk(1600, 0.5))
    with caplog.at_level(logging.WARNING):
        await _drain(client)
    assert _cold_warnings(caplog) == []


async def test_a_short_prompt_is_not_logged_however_slow(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client_with_ndjson(_final_chunk(40, 20.0))
    with caplog.at_level(logging.WARNING):
        await _drain(client)
    assert _cold_warnings(caplog) == []


async def test_a_request_that_expects_a_cold_read_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The cache anchor's first read is cold by design, so it opts out of the warning."""
    client = _client_with_ndjson(_final_chunk(1600, 20.0))
    request = ModelRequest(
        model="gemma4:26b",
        messages=[ModelMessage(role="user", content="a")],
        expect_cold=True,
    )
    with caplog.at_level(logging.WARNING):
        async for _event in client.stream(request):
            pass
    assert _cold_warnings(caplog) == []


_THINK_FIXTURE = Path(__file__).parent / "fixtures" / "ollama_think_stream.ndjson"


def _think_request(*, think: bool) -> ModelRequest:
    return ModelRequest(
        model="test-model:1b",
        messages=[ModelMessage(role="user", content="hi")],
        tools=[],
        think=think,
    )


async def _captured_body(request: ModelRequest) -> dict:
    captured: dict = {}

    def handler(http_request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(http_request.content))
        return httpx.Response(200, content=_DONE_CHUNK)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaModelClient(base_url="http://test", http_client=http)
    _ = [ev async for ev in client.stream(request)]
    return captured


async def test_think_true_request_body_sends_think_true() -> None:
    captured = await _captured_body(_think_request(think=True))

    assert captured["think"] is True


async def test_default_request_body_still_sends_think_false() -> None:
    captured = await _captured_body(_think_request(think=False))

    assert captured["think"] is False
    assert ModelRequest(model="test-model:1b", messages=[]).think is False


async def test_stream_yields_thinking_deltas_before_text_from_recorded_fixture() -> None:
    raw_lines = [line for line in _THINK_FIXTURE.read_text().splitlines() if line.strip()]
    expected = "".join(
        json.loads(line).get("message", {}).get("thinking", "") for line in raw_lines
    )
    client = _client_with_ndjson(*raw_lines)

    events = [ev async for ev in client.stream(_think_request(think=True))]

    kinds = [type(e).__name__ for e in events]
    assert kinds[-1] == "Completed" and kinds.count("Completed") == 1
    body = kinds[:-1]
    # Zero or more ThinkingDelta, then TextDelta only.
    first_text = body.index("TextDelta")
    assert set(body[:first_text]) <= {"ThinkingDelta"}
    assert set(body[first_text:]) == {"TextDelta"}
    thinking = "".join(e.text for e in events if isinstance(e, ThinkingDelta))
    assert thinking == expected
    assert thinking
    assert all("<think>" not in e.text for e in events if isinstance(e, TextDelta))


async def test_thinking_text_never_enters_text_deltas() -> None:
    client = _client_with_ndjson(
        '{"message":{"role":"assistant","content":"","thinking":"secret plan"},"done":false}',
        '{"message":{"role":"assistant","content":"Hello."},"done":false}',
        '{"message":{"role":"assistant","content":""},"done":true,"done_reason":"stop"}',
    )

    events = [ev async for ev in client.stream(_think_request(think=True))]

    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Hello."
    assert [e.text for e in events if isinstance(e, ThinkingDelta)] == ["secret plan"]
