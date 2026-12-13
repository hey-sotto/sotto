# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""End-to-end conformance gate for the orchestrator HTTP surface (api.md section 12).

This suite is the single place that pins the on-the-wire contract so two
independent implementations of the endpoints cannot diverge. It exercises the
whole surface through the ASGI app: ``GET /health``, non-streamed and streamed
``POST /v1/chat/completions``, the OpenAI error envelope, project/chat id
routing, and the projects/chats/messages REST surface, plus the phase-1
golden-path persistence slice (testing.md section 8) driven through the HTTP
layer against a real on-disk SQLite store.

The model backend is the deterministic in-process fake the agent-loop contract
defines (agent-loop.md section 9). The spec calls it ``FakeModelClient``; in this
codebase that concept is realized as ``ScriptedModelClient`` (a fixed reply) and
``EchoModelClient`` (echoes the user turn). No GPU, no network, and no real model
tag is touched, so the whole suite runs to a deterministic verdict under
``uv run pytest``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator import __version__
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.schemas import ChatCompletionResponse
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import ChatStore

# The fixed reply the scripted backend emits. Multi-token so the streamed path
# produces several content chunks whose concatenation must reconstruct it.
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


@pytest.fixture
def sqlite_db(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Return a SQLAlchemy URL for a fresh, migrated on-disk SQLite database.

    Returns:
        A ``sqlite+pysqlite`` URL pointing at a throwaway database file. The file
        path is stable for the test, so a second ``build_store`` over the same URL
        reopens the same database (the restart slice).
    """
    db_path = tmp_path_factory.mktemp("conformance") / "app.db"
    return f"sqlite+pysqlite:///{db_path}"


@pytest.fixture(autouse=True)
def sqlite_store(sqlite_db: str, monkeypatch: pytest.MonkeyPatch) -> ChatStore:
    """Back the app with a fresh, migrated SQLite store per test.

    Routing creates and reads chats and projects (api.md section 7), so each test
    gets an isolated on-disk store and a reset default-project cache. SQLite (not
    the dict backend) is used so the persistence assertions exercise the real
    store, and the restart slice can reopen the same file.

    Returns:
        The SQLite-backed store bound to the app for this test.
    """
    fresh = build_store(sqlite_db)
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


@pytest.fixture(autouse=True)
def scripted_backend() -> Iterator[None]:
    """Drive every turn with the deterministic scripted reply (FakeModelClient)."""
    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
        [ScriptedStep(text=FAKE_REPLY, chunk_size=4)]
    )
    yield
    app.dependency_overrides.pop(get_model_client, None)


def _parse_sse(body: str) -> list[str]:
    """Return the raw ``data:`` payloads from an SSE body, in arrival order.

    Arguments:
        body: The full SSE response body.

    Returns:
        Each ``data:`` payload string, with the ``data: `` prefix stripped.
    """
    payloads: list[str] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            payloads.append(line[len("data: ") :])
    return payloads


# --- health ----------------------------------------------------------------


async def test_health_returns_status_and_version(client: httpx.AsyncClient) -> None:
    """GET /health is 200 with {"status": "ok", "version": <package version>}."""
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


# --- non-streamed completion -----------------------------------------------


async def test_non_streamed_completion_matches_schema_and_echoes_ids(
    client: httpx.AsyncClient,
) -> None:
    """A non-streamed completion validates against ChatCompletionResponse (api.md 8.1).

    Asserts the OpenAI shape (object, single choice, index 0, assistant role, stop
    reason, populated usage), that the served backend tag is reported, and that the
    resolved project/chat ids appear both in the body and in the
    X-Sotto-Project-Id / X-Sotto-Chat-Id response headers.

    The wire-shape fields (object, finish_reason) are asserted against the raw JSON
    body, not the re-validated model: ChatCompletionResponse supplies defaults for
    both, so a server that omitted them on the wire would still parse, and only a
    raw-dict check actually pins the bytes a conforming server must send.
    """
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")

    body = response.json()
    # Validate against the schema, then assert the wire fields on the raw dict so
    # schema defaults cannot mask an omitted field.
    parsed = ChatCompletionResponse.model_validate(body)
    assert body["object"] == "chat.completion"
    assert len(body["choices"]) == 1
    assert body["choices"][0]["index"] == 0
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert body["choices"][0]["message"]["content"] == FAKE_REPLY
    assert body["choices"][0]["finish_reason"] == "stop"
    assert {"prompt_tokens", "completion_tokens", "total_tokens"} <= body["usage"].keys()
    assert parsed.usage.total_tokens > 0

    # The served backend tag is reported, never the request alias (api.md 6, 12).
    assert body["model"] == "sotto-test-model:latest"
    assert "system_fingerprint" not in body

    # The OpenAI-required keys are unchanged by the additive sotto_activity field.
    assert {"id", "object", "created", "model", "choices", "usage"} <= body.keys()
    assert body["choices"][0].keys() == {"index", "message", "finish_reason"}
    assert body["choices"][0]["message"].keys() == {"role", "content"}
    assert body["sotto_activity"][-1]["kind"] == "served"

    assert body["project_id"] and body["chat_id"]
    assert response.headers["X-Sotto-Project-Id"] == body["project_id"]
    assert response.headers["X-Sotto-Chat-Id"] == body["chat_id"]


# --- streamed completion ---------------------------------------------------


async def test_streamed_completion_follows_five_step_sequence(
    client: httpx.AsyncClient,
) -> None:
    """A streamed completion follows the exact api.md 8.3 sequence (conformance gate).

    Role-first chunk with delta.role and no content; content chunks whose
    concatenated delta.content reconstruct the reply byte-for-byte; exactly one
    terminal chunk with delta == {} carrying the only non-null finish_reason; a
    terminating data: [DONE] line; and one shared chatcmpl- id on every chunk.
    """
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

    chunks = [json.loads(p) for p in payloads if p != "[DONE]"]
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)

    # The same completion id is shared by every chunk.
    ids = {c["id"] for c in chunks}
    assert len(ids) == 1
    assert ids.pop().startswith("chatcmpl-")

    # Every chunk reports the served backend tag (api.md section 6, section 12).
    assert {c["model"] for c in chunks} == {"sotto-test-model:latest"}

    # Role-first chunk: delta carries only the role, finish_reason null.
    role = chunks[0]
    assert role["choices"][0]["delta"] == {"role": "assistant"}
    assert role["choices"][0]["finish_reason"] is None

    # Content chunks reconstruct the reply byte-for-byte.
    content = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks[1:-1])
    assert content == FAKE_REPLY

    # Exactly one terminal chunk: empty delta, the only non-null finish_reason.
    terminal = chunks[-1]
    assert terminal["choices"][0]["delta"] == {}
    assert terminal["choices"][0]["finish_reason"] == "stop"
    non_null = [c for c in chunks if c["choices"] and c["choices"][0]["finish_reason"] is not None]
    assert non_null == [terminal]


async def test_stream_usage_chunk_present_only_when_requested(
    client: httpx.AsyncClient,
) -> None:
    """include_usage adds exactly one trailing usage-only chunk before [DONE] (api.md 8.5)."""

    async def usage_chunks(include: bool) -> list[dict[str, object]]:
        payload = {
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        }
        if include:
            payload["stream_options"] = {"include_usage": True}
        async with client.stream("POST", "/v1/chat/completions", json=payload) as response:
            body = "".join([chunk async for chunk in response.aiter_text()])
        return [
            json.loads(p)
            for p in _parse_sse(body)
            if p != "[DONE]" and json.loads(p)["choices"] == []
        ]

    with_usage = await usage_chunks(include=True)
    assert len(with_usage) == 1
    assert {"prompt_tokens", "completion_tokens", "total_tokens"} <= with_usage[0]["usage"].keys()

    without_usage = await usage_chunks(include=False)
    assert without_usage == []


# --- error envelope (api.md section 9) -------------------------------------


async def test_empty_messages_is_400_invalid_request(client: httpx.AsyncClient) -> None:
    """Empty messages returns 400 invalid_request_error / messages_empty (api.md 9)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": []},
    )

    assert response.status_code == 400
    assert "detail" not in response.json()
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "messages_empty"
    assert error["param"] == "messages"


async def test_unknown_model_is_404_model_not_found(client: httpx.AsyncClient) -> None:
    """An unknown model returns 404 model_not_found (api.md 6, 9)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "no-such-model", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 404
    assert "detail" not in response.json()
    error = response.json()["error"]
    assert error["type"] == "not_found"
    assert error["code"] == "model_not_found"
    assert error["param"] == "model"


async def test_unknown_project_is_404_project_not_found(client: httpx.AsyncClient) -> None:
    """An unknown project id returns 404 project_not_found (api.md 7.3, 9)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": "proj_missing"},
    )

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["type"] == "not_found"
    assert error["code"] == "project_not_found"
    assert error["param"] == "project_id"


async def test_unknown_chat_is_404_chat_not_found(
    client: httpx.AsyncClient, sqlite_store: ChatStore
) -> None:
    """An unknown chat under a real project returns 404 chat_not_found (api.md 7.3, 9)."""
    project = sqlite_store.create_project("home")

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": project.id, "X-Sotto-Chat-Id": "chat_missing"},
    )

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["type"] == "not_found"
    assert error["code"] == "chat_not_found"
    assert error["param"] == "chat_id"


async def test_header_body_id_mismatch_is_400_id_conflict(client: httpx.AsyncClient) -> None:
    """A header/body id disagreement returns 400 id_conflict (api.md 7.3, 9)."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": "proj_body",
        },
        headers={"X-Sotto-Project-Id": "proj_header"},
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "id_conflict"
    assert error["param"] == "project_id"


async def test_unknown_openai_field_is_ignored(client: httpx.AsyncClient) -> None:
    """An unknown OpenAI field (seed) is ignored, not rejected (api.md 5.1, 12)."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "seed": 7,
        },
    )

    assert response.status_code == 200


async def test_authorization_header_is_neither_required_nor_validated(
    client: httpx.AsyncClient,
) -> None:
    """No Authorization value is required or validated (api.md 3.1, section 12).

    Peer trust is the iroh identity enforced at the sidecar, not an HTTP concern,
    so the orchestrator must serve identically whether the request carries no
    Authorization header or a bogus one, and never return 401/403.
    """
    payload = {"model": "sotto", "messages": [{"role": "user", "content": "hi"}]}

    without = await client.post("/v1/chat/completions", json=payload)
    with_bogus = await client.post(
        "/v1/chat/completions",
        json=payload,
        headers={"Authorization": "Bearer not-a-real-token"},
    )

    assert without.status_code == 200
    assert with_bogus.status_code == 200


async def test_mid_stream_error_ends_without_done(client: httpx.AsyncClient) -> None:
    """A mid-stream backend error emits the error envelope and no [DONE] (api.md 9.2, 12).

    The absence of the [DONE] sentinel is the definitive failure signal, so a
    conforming server must close a failed stream with a top-level error event and
    without the terminator.
    """
    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
        [ScriptedStep(text="partial", finish_reason="error")]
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
    assert json.loads(payloads[-1])["error"]["type"] == "upstream_error"


# --- projects/chats/messages REST surface (data-and-rest.md) ---------------


async def test_project_crud_happy_path_and_errors(client: httpx.AsyncClient) -> None:
    """Create/list/get a project, plus the 404 and 400 cases (data-and-rest.md 4)."""
    created = await client.post("/v1/projects", json={"name": "Planning"})
    assert created.status_code == 201
    project = created.json()

    fetched = await client.get(f"/v1/projects/{project['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == project

    listed = await client.get("/v1/projects")
    assert listed.status_code == 200
    assert project["id"] in {p["id"] for p in listed.json()["items"]}

    missing = await client.get("/v1/projects/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["type"] == "not_found"

    invalid = await client.post("/v1/projects", json={})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["type"] == "invalid_request_error"


async def test_chat_crud_happy_path_and_errors(client: httpx.AsyncClient) -> None:
    """Create/list/get a chat, plus the unknown-project 404 (data-and-rest.md 4)."""
    project = (await client.post("/v1/projects", json={"name": "P"})).json()

    created = await client.post("/v1/chats", json={"project_id": project["id"]})
    assert created.status_code == 201
    chat = created.json()
    assert chat["project_id"] == project["id"]

    fetched = await client.get(f"/v1/chats/{chat['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == chat

    listed = await client.get("/v1/chats", params={"project_id": project["id"]})
    assert listed.status_code == 200
    assert [c["id"] for c in listed.json()["items"]] == [chat["id"]]

    missing = await client.post("/v1/chats", json={"project_id": "nope"})
    assert missing.status_code == 404
    assert missing.json()["error"]["param"] == "project_id"

    unknown_chat = await client.get("/v1/chats/nope")
    assert unknown_chat.status_code == 404


async def test_message_list_happy_path_and_unknown_chat(
    client: httpx.AsyncClient, sqlite_store: ChatStore
) -> None:
    """List a chat's messages chronologically; an unknown chat is 404 (data-and-rest.md 4)."""
    from orchestrator.store import Message

    chat = (await client.post("/v1/chats", json={})).json()
    sqlite_store.append_message(chat["id"], Message(role="user", content="hi", created_at=1.0))
    sqlite_store.append_message(
        chat["id"], Message(role="assistant", content="hello", created_at=2.0)
    )

    response = await client.get(f"/v1/chats/{chat['id']}/messages")
    assert response.status_code == 200
    assert [m["content"] for m in response.json()["items"]] == ["hi", "hello"]

    missing = await client.get("/v1/chats/nope/messages")
    assert missing.status_code == 404
    assert missing.json()["error"]["type"] == "not_found"


# --- golden-path persistence through the HTTP layer (testing.md section 8) --


async def test_missing_chat_id_creates_chat_and_persists_turn(
    client: httpx.AsyncClient, sqlite_store: ChatStore
) -> None:
    """Omitting the chat id creates a chat and persists the user turn then the reply.

    The phase-1 golden-path persistence slice (testing.md section 8) driven
    through the HTTP layer: with no X-Sotto-Chat-Id the server creates a chat via
    the ChatStore, returns its id, and the persisted chat holds the incoming user
    message and the assistant reply in order (data-and-rest.md section 6).
    """
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    chat_id = response.json()["chat_id"]
    assert chat_id
    assert response.headers["X-Sotto-Chat-Id"] == chat_id

    messages = sqlite_store.list_messages(chat_id).items
    assert [(m.role, m.content) for m in messages] == [
        ("user", "hi"),
        ("assistant", FAKE_REPLY),
    ]


async def test_only_the_latest_user_turn_is_persisted(
    client: httpx.AsyncClient, sqlite_store: ChatStore
) -> None:
    """Replayed history is not re-persisted: only the incoming user turn is saved.

    A request that replays prior turns plus a fresh user message must persist only
    the latest user message, not the whole transcript (data-and-rest.md section 6
    step 1, "the incoming user turn"). This pins the anti-replay guarantee so the
    durable record is not duplicated each turn.
    """
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [
                {"role": "user", "content": "first turn"},
                {"role": "assistant", "content": "first reply"},
                {"role": "user", "content": "second turn"},
            ],
        },
    )

    assert response.status_code == 200
    chat_id = response.json()["chat_id"]
    messages = sqlite_store.list_messages(chat_id).items
    assert [(m.role, m.content) for m in messages] == [
        ("user", "second turn"),
        ("assistant", FAKE_REPLY),
    ]


async def test_persistence_survives_a_store_restart(
    client: httpx.AsyncClient, sqlite_db: str
) -> None:
    """The persisted turn survives reopening a fresh SqlChatStore over the same file.

    Invariant 6 of the ChatStore contract, run end-to-end through the HTTP layer
    (testing.md section 8): after a completion, dropping the store and building a
    new SqlChatStore against the same SQLite file still finds the project, the
    chat, and both messages in order.
    """
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    project_id, chat_id = body["project_id"], body["chat_id"]

    # Restart: a brand-new store instance over the same on-disk database file.
    # SqlChatStore normalizes the async driver to sync internally.
    reopened = SqlChatStore(sqlite_db)
    assert reopened.get_project(project_id) is not None
    assert reopened.get_chat(chat_id) is not None
    messages = reopened.list_messages(chat_id).items
    assert [(m.role, m.content) for m in messages] == [
        ("user", "hi"),
        ("assistant", FAKE_REPLY),
    ]


async def test_store_false_records_nothing(
    client: httpx.AsyncClient, sqlite_store: ChatStore
) -> None:
    """``store: false`` leaves the canonical store untouched (api.md section 7.5).

    The stateless opt-out, pinned against a real on-disk store: the turn answers
    normally, the project still resolves and is echoed, but no chat is created,
    the chat id is reported as null, and the ``X-Sotto-Chat-Id`` header is omitted
    rather than sent empty.
    """
    before = len(sqlite_store.list_chats().items)

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "store": False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"] == FAKE_REPLY
    assert body["project_id"]
    assert body["chat_id"] is None
    assert "X-Sotto-Chat-Id" not in response.headers
    assert len(sqlite_store.list_chats().items) == before
