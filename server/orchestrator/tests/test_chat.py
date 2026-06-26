"""Tests for the chat completions endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from orchestrator.main import app


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_chat_completion_echoes_user_message(client: httpx.AsyncClient) -> None:
    """The stub echoes the latest user message in OpenAI response shape."""
    payload = {
        "model": "sotto-dev",
        "messages": [
            {"role": "system", "content": "you are helpful"},
            {"role": "user", "content": "hello world"},
        ],
    }

    response = await client.post("/v1/chat/completions", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "sotto-dev"
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert body["choices"][0]["message"]["content"] == "echo: hello world"
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"]["total_tokens"] > 0


async def test_chat_completion_rejects_empty_messages(client: httpx.AsyncClient) -> None:
    """An empty messages list is rejected with a 400."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto-dev", "messages": []},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "messages must not be empty"
