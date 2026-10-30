# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for OllamaModelClient native model-management methods (issue #226).

The list/loaded/pin/pull methods hit Ollama's native ``/api/*`` endpoints, which
the OpenAI-compatible surface cannot cover (it ignores ``keep_alive``, so it
cannot pin a model warm). All are exercised with a mocked httpx transport, so no
live Ollama or GPU is needed.
"""

from __future__ import annotations

import json

import httpx
import pytest

from orchestrator.model.backends.ollama import ModelBackendError, OllamaModelClient


def _client(handler) -> OllamaModelClient:  # type: ignore[no-untyped-def]
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, base_url="http://test")
    return OllamaModelClient(base_url="http://test", http_client=http)


async def test_list_models_normalizes_tags() -> None:
    """list_models returns name/size/modified_at/digest from native /api/tags."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "gemma4:26b",
                        "size": 17,
                        "modified_at": "2026-01-01T00:00:00Z",
                        "digest": "sha256:aa",
                        "capabilities": ["completion", "tools"],
                    },
                    {"name": "gemma4:31b", "size": 21, "modified_at": "2026-02-02T00:00:00Z"},
                ]
            },
        )

    client = _client(handler)
    models = await client.list_models()
    assert [m["name"] for m in models] == ["gemma4:26b", "gemma4:31b"]
    assert models[0] == {
        "name": "gemma4:26b",
        "size": 17,
        "modified_at": "2026-01-01T00:00:00Z",
        "digest": "sha256:aa",
        "capabilities": ["completion", "tools"],
    }
    assert models[1]["digest"] is None
    # An engine too old to report capabilities leaves them unknown, not empty.
    assert models[1]["capabilities"] is None


async def test_list_models_skips_nameless_entries() -> None:
    """A malformed entry without a name is dropped, not surfaced as None."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"size": 1}, {"name": "ok"}]})

    client = _client(handler)
    models = await client.list_models()
    assert [m["name"] for m in models] == ["ok"]


async def test_list_models_raises_on_backend_error() -> None:
    """A non-2xx from the backend surfaces a ModelBackendError with the status."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client = _client(handler)
    with pytest.raises(ModelBackendError) as excinfo:
        await client.list_models()
    assert excinfo.value.status_code == 500


async def test_loaded_models_normalizes_ps() -> None:
    """loaded_models returns name/size_vram/expires_at from native /api/ps."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/ps"
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "gemma4:26b", "size_vram": 99, "expires_at": "2026-12-31T00:00:00Z"}
                ]
            },
        )

    client = _client(handler)
    loaded = await client.loaded_models()
    assert loaded == [
        {
            "name": "gemma4:26b",
            "size_vram": 99,
            "expires_at": "2026-12-31T00:00:00Z",
            "digest": None,
        }
    ]


async def test_pin_posts_keep_alive_forever() -> None:
    """pin posts an empty-prompt generate with keep_alive: -1, then verifies residency."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"done": True})
        # pin now confirms the model is resident via /api/ps before reporting success.
        assert request.url.path == "/api/ps"
        return httpx.Response(200, json={"models": [{"name": "gemma4:31b"}]})

    client = _client(handler)
    await client.pin("gemma4:31b")
    assert seen == {"model": "gemma4:31b", "prompt": "", "keep_alive": -1, "stream": False}


async def test_pin_raises_when_backend_accepts_but_model_not_resident() -> None:
    """A 200 generate that does not leave the model in /api/ps is a failed pin (issue #388).

    The phantom "active but not loaded" case: a tag Ollama cannot serve answers the empty
    generate without loading, so pin must raise rather than report a false success.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        # A name miss looks the tag's digest up in /api/tags before giving up.
        assert request.url.path in {"/api/ps", "/api/tags"}
        return httpx.Response(200, json={"models": []})

    client = _client(handler)
    with pytest.raises(ModelBackendError, match="did not become resident"):
        await client.pin("gemma4:26b-mlx")


async def test_pin_raises_model_not_found_on_404() -> None:
    """An unknown tag (404 from the backend) surfaces status_code 404."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model 'nope' not found"})

    client = _client(handler)
    with pytest.raises(ModelBackendError) as excinfo:
        await client.pin("nope")
    assert excinfo.value.status_code == 404


async def test_pin_raises_on_transport_failure() -> None:
    """An unreachable backend surfaces a ModelBackendError with no status."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = _client(handler)
    with pytest.raises(ModelBackendError) as excinfo:
        await client.pin("gemma4:26b")
    assert excinfo.value.status_code is None


async def test_unload_posts_keep_alive_zero() -> None:
    """unload asks /api/generate to release the model now (keep_alive 0)."""
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/generate"
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"done": True})

    await _client(handler).unload("gemma4:26b")
    assert seen == [{"model": "gemma4:26b", "keep_alive": 0, "stream": False}]


async def test_unload_raises_on_backend_error() -> None:
    """A rejected unload surfaces as ModelBackendError carrying the status."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    with pytest.raises(ModelBackendError) as info:
        await _client(handler).unload("gemma4:26b")
    assert info.value.status_code == 500


async def test_pull_streams_progress_objects() -> None:
    """pull yields each newline-delimited JSON progress object from /api/pull."""
    body = (
        json.dumps({"status": "pulling manifest"})
        + "\n"
        + json.dumps({"status": "downloading", "total": 100, "completed": 40})
        + "\n"
        + json.dumps({"status": "success"})
        + "\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/pull"
        assert json.loads(request.content) == {"model": "gemma4:26b", "stream": True}
        return httpx.Response(200, content=body.encode())

    client = _client(handler)
    events = [event async for event in client.pull("gemma4:26b")]
    assert events[0] == {"status": "pulling manifest"}
    assert events[1]["completed"] == 40
    assert events[-1] == {"status": "success"}


async def test_pull_yields_terminal_error_on_bad_status() -> None:
    """A non-2xx pull yields one terminal error object rather than raising."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    client = _client(handler)
    events = [event async for event in client.pull("nope")]
    assert len(events) == 1
    assert events[0]["status"] == "error"


async def test_pull_yields_terminal_error_on_transport_failure() -> None:
    """A transport failure mid-pull yields one terminal error object."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = _client(handler)
    events = [event async for event in client.pull("gemma4:26b")]
    assert events[0]["status"] == "error"
