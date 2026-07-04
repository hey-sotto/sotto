# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Phase 1 golden-path end-to-end test (testing.md section 8).

This is the single automated test that proves the Phase 1 server text loop is
real: create a project and a chat through the REST surface, run a user turn
through the OpenAI-compatible completion endpoint both non-streamed and streamed
against a deterministic fake model, and confirm every turn is persisted and
retrievable through the messages REST endpoint.

Everything runs against an on-disk SQLite store and the in-process fake model
client the agent-loop contract defines (agent-loop.md section 9): no GPU, no
network, no real model tag. The whole flow is therefore ``test:ci`` and a runner
can close on it (testing.md section 2).

Lower-tier conformance slices (SSE framing, error envelope, id routing,
store-restart persistence) live in ``test_api_conformance.py``. This file is the
one cohesive golden path the issue queue points at; keep it readable as the
phase-1 acceptance narrative.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore

# The fixed reply the fake model emits for every turn. Multi-token so the
# streamed path produces several content chunks whose concatenation must
# reconstruct it byte-for-byte.
FAKE_REPLY = "The capital of France is Paris."


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def sqlite_store(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> ChatStore:
    """Back the app with a fresh, migrated on-disk SQLite store (testing.md 8).

    The golden path asserts on the real default store, so each test gets an
    isolated migrated SQLite file (not the dict backend) and a reset
    default-project cache.

    Returns:
        The SQLite-backed store bound to the app for this test.
    """
    db_path = tmp_path_factory.mktemp("golden") / "app.db"
    fresh = build_store(f"sqlite+pysqlite:///{db_path}")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


@pytest.fixture(autouse=True)
def fake_model() -> Iterator[None]:
    """Drive every turn with the deterministic fake reply (FakeModelClient).

    A matcher returns the same scripted step for each call so both turns in the
    golden path get the identical reply without exhausting a step list.
    """
    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
        matcher=lambda _request: ScriptedStep(text=FAKE_REPLY, chunk_size=4)
    )
    yield
    app.dependency_overrides.pop(get_model_client, None)


def _reconstruct_streamed_reply(body: str) -> str:
    """Reconstruct the assistant reply from an SSE completion body.

    Concatenates every ``delta.content`` across the ``chat.completion.chunk``
    events in arrival order, stopping at the ``data: [DONE]`` sentinel, which is
    exactly how a streaming client (and TTS) reassembles the spoken reply.

    Arguments:
        body: The full ``text/event-stream`` response body.

    Returns:
        The concatenated assistant text.
    """
    content = ""
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[len("data: ") :]
        if payload == "[DONE]":
            break
        chunk = json.loads(payload)
        for choice in chunk.get("choices", []):
            content += choice.get("delta", {}).get("content", "")
    return content


async def test_phase1_golden_path(client: httpx.AsyncClient) -> None:
    """Create a project and chat, complete a turn both ways, read it back (testing.md 8).

    The full phase-1 slice through the public HTTP surface:

    1. Create a project via ``POST /v1/projects``.
    2. Create a chat in it via ``POST /v1/chats``.
    3. Post a user turn to ``POST /v1/chat/completions`` non-streamed against the
       fake model and assert the assistant reply.
    4. Post a second user turn streamed and assert the reply reconstructs from the
       SSE chunks byte-for-byte.
    5. Read the chat back via ``GET /v1/chats/{id}/messages`` and assert both user
       turns and both assistant replies are persisted in order.
    """
    # 1. Create a project.
    created_project = await client.post("/v1/projects", json={"name": "Home"})
    assert created_project.status_code == 201
    project_id = created_project.json()["id"]
    assert project_id

    # 2. Create a chat in that project.
    created_chat = await client.post("/v1/chats", json={"project_id": project_id})
    assert created_chat.status_code == 201
    chat = created_chat.json()
    chat_id = chat["id"]
    assert chat["project_id"] == project_id

    routing = {"X-Sotto-Project-Id": project_id, "X-Sotto-Chat-Id": chat_id}

    # 3. Non-streamed completion against the fake model.
    non_streamed = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "What's the capital of France?"}],
            "stream": False,
        },
        headers=routing,
    )
    assert non_streamed.status_code == 200
    body = non_streamed.json()
    assert body["choices"][0]["message"]["content"] == FAKE_REPLY
    # The turn stayed in the project and chat we created, never the default.
    assert body["project_id"] == project_id
    assert body["chat_id"] == chat_id

    # 4. Streamed completion against the same chat.
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto-fast",
            "messages": [{"role": "user", "content": "Say it again."}],
            "stream": True,
        },
        headers=routing,
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["X-Sotto-Chat-Id"] == chat_id
        stream_body = "".join([chunk async for chunk in response.aiter_text()])
    assert _reconstruct_streamed_reply(stream_body) == FAKE_REPLY

    # 5. Read the persisted turns back through the messages REST endpoint.
    messages = await client.get(f"/v1/chats/{chat_id}/messages")
    assert messages.status_code == 200
    persisted = [(m["role"], m["content"]) for m in messages.json()["items"]]
    assert persisted == [
        ("user", "What's the capital of France?"),
        ("assistant", FAKE_REPLY),
        ("user", "Say it again."),
        ("assistant", FAKE_REPLY),
    ]
