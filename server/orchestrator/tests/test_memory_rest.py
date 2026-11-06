# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the memory management REST surface (memory.md section 7).

These exercise the ``/v1/memories`` CRUD handlers, the surface the phone and
mac-app drive to view, edit, and forget stored memories, against a fresh
in-memory ``MemoryStore`` per test. They cover the documented happy paths, the
scope/project coupling rejection, the re-embed on a content edit, and the error
cases. The error envelope is the api.md OpenAI shape (``{"error": {...}}``) the
app installs globally, and validation failures carry the store's stable codes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.embedding import DeterministicEmbedder
from orchestrator.main import app
from orchestrator.memory import InMemoryMemoryStore, MemoryStore
from orchestrator.vector_index import InMemoryVectorIndex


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
def isolated_memory_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryStore]:
    """Swap the process memory store for a fresh, isolated one per test.

    Returns:
        The fresh memory store backing the app for this test.
    """
    fresh: MemoryStore = InMemoryMemoryStore()
    monkeypatch.setattr("orchestrator.main.memory_store", fresh)
    yield fresh


@pytest.fixture
def work_project() -> str:
    """Create a real project in the chat store and return its id.

    A project-scoped memory must name a project the store actually has (memory.md
    section 7), so tests that bind a memory to a project seed one here rather than
    inventing a free-form id the create/patch handlers now reject with a 404.
    """
    from orchestrator.main import store

    return store.create_project("work").id


@pytest.fixture
def home_project() -> str:
    """Create a second real project so a two-project listing has distinct owners."""
    from orchestrator.main import store

    return store.create_project("home").id


def _error(body: dict) -> dict:
    """Return the error envelope from a response body, asserting its shape."""
    assert "error" in body, body
    return body["error"]


# --- Create ----------------------------------------------------------------


async def test_create_global_memory(client: httpx.AsyncClient) -> None:
    """A global create returns 201 with the wire fields and defaults."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Prefers metric units and 24-hour time.", "scope": "global"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["content"] == "Prefers metric units and 24-hour time."
    assert body["scope"] == "global"
    assert body["project_id"] is None
    assert body["source"] == "user"
    assert body["pinned"] is False
    assert body["use_count"] == 0
    assert body["last_used_at"] is None
    assert isinstance(body["id"], str) and len(body["id"]) == 36
    assert isinstance(body["created_at"], (int, float))
    assert isinstance(body["updated_at"], (int, float))
    # No embedding vector ever crosses the wire (spec section 1.3).
    assert "embedding" not in body


async def test_create_project_memory(client: httpx.AsyncClient, work_project: str) -> None:
    """A project create with a project_id returns 201 and round-trips scope."""
    response = await client.post(
        "/v1/memories",
        json={
            "content": "Deploy window is Tuesdays after 6pm.",
            "scope": "project",
            "project_id": work_project,
            "source": "assistant",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["scope"] == "project"
    assert body["project_id"] == work_project
    assert body["source"] == "assistant"


async def test_create_project_memory_unknown_project_is_404(client: httpx.AsyncClient) -> None:
    """A project memory naming a project the store lacks is a 404 (memory.md 7)."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Work fact.", "scope": "project", "project_id": "no-such-project"},
    )

    assert response.status_code == 404
    error = _error(response.json())
    assert error["type"] == "not_found"
    assert error["code"] == "project_not_found"
    assert error["param"] == "project_id"


async def test_create_project_scope_without_project_id_is_422(client: httpx.AsyncClient) -> None:
    """A project memory that names no project is a 422 with the coupling code."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Work fact.", "scope": "project"},
    )

    assert response.status_code == 422
    error = _error(response.json())
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "scope_project_coupled"
    assert error["param"] == "scope"


async def test_create_global_scope_with_project_id_is_422(client: httpx.AsyncClient) -> None:
    """A global memory carrying a project_id is a 422 with the coupling code."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Global fact.", "scope": "global", "project_id": "proj-work"},
    )

    assert response.status_code == 422
    assert _error(response.json())["code"] == "scope_project_coupled"


async def test_create_empty_content_is_422(client: httpx.AsyncClient) -> None:
    """Empty content is a 422 with the store's content code, not a 500."""
    response = await client.post("/v1/memories", json={"content": "", "scope": "global"})

    assert response.status_code == 422
    assert _error(response.json())["code"] == "content_empty"


async def test_create_overlong_content_is_422(client: httpx.AsyncClient) -> None:
    """Content past the 2000-char bound is a 422 with the store's code."""
    response = await client.post(
        "/v1/memories",
        json={"content": "x" * 2001, "scope": "global"},
    )

    assert response.status_code == 422
    error = _error(response.json())
    assert error["code"] == "content_too_long"
    # The offending field is the content, not the scope (api.md section 9).
    assert error["param"] == "content"


async def test_create_rejects_client_embedding(client: httpx.AsyncClient) -> None:
    """A client-sent embedding is rejected with the documented code (section 7)."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Fact.", "scope": "global", "embedding": [0.1, 0.2, 0.3]},
    )

    assert response.status_code == 422
    assert _error(response.json())["code"] == "embedding_not_accepted"


async def test_create_unknown_field_is_422(client: httpx.AsyncClient) -> None:
    """An unknown field is rejected by the strict schema, not silently dropped."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Fact.", "scope": "global", "typo": True},
    )

    assert response.status_code == 422


async def test_create_missing_scope_is_422(client: httpx.AsyncClient) -> None:
    """Scope is required; omitting it is a schema 422."""
    response = await client.post("/v1/memories", json={"content": "Fact."})

    assert response.status_code == 422


async def test_create_invalid_scope_value_is_422(client: httpx.AsyncClient) -> None:
    """A scope outside the enum is a schema 422."""
    response = await client.post(
        "/v1/memories",
        json={"content": "Fact.", "scope": "chat"},
    )

    assert response.status_code == 422


# --- List and get ----------------------------------------------------------


async def _seed(client: httpx.AsyncClient, content: str, scope: str, **extra: object) -> str:
    """Create a memory and return its id."""
    response = await client.post(
        "/v1/memories",
        json={"content": content, "scope": scope, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_list_returns_data_envelope(client: httpx.AsyncClient, work_project: str) -> None:
    """List returns a ``{"data": [...]}`` envelope with every live memory."""
    await _seed(client, "Global one.", "global")
    await _seed(client, "Work fact.", "project", project_id=work_project)

    response = await client.get("/v1/memories")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"data"}
    assert len(body["data"]) == 2


async def test_list_filters_by_scope(client: httpx.AsyncClient, work_project: str) -> None:
    """The scope filter narrows the listing to that scope only."""
    await _seed(client, "Global one.", "global")
    await _seed(client, "Work fact.", "project", project_id=work_project)

    response = await client.get("/v1/memories", params={"scope": "global"})

    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data) == 1
    assert data[0]["scope"] == "global"


async def test_list_filters_by_project_id(
    client: httpx.AsyncClient, work_project: str, home_project: str
) -> None:
    """The project_id filter narrows the listing to that project's memories."""
    await _seed(client, "Work fact.", "project", project_id=work_project)
    await _seed(client, "Home fact.", "project", project_id=home_project)

    response = await client.get("/v1/memories", params={"project_id": work_project})

    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data) == 1
    assert data[0]["project_id"] == work_project


async def test_list_invalid_scope_is_422(client: httpx.AsyncClient) -> None:
    """An unknown scope filter is a 422 with a stable code, not an empty list."""
    response = await client.get("/v1/memories", params={"scope": "chat"})

    assert response.status_code == 422
    assert _error(response.json())["code"] == "invalid_scope"


async def test_get_one_memory(client: httpx.AsyncClient) -> None:
    """A get by id returns exactly that memory."""
    memory_id = await _seed(client, "A durable fact.", "global")

    response = await client.get(f"/v1/memories/{memory_id}")

    assert response.status_code == 200
    assert response.json()["id"] == memory_id


async def test_get_unknown_memory_is_404(client: httpx.AsyncClient) -> None:
    """An unknown id is a 404 in the error envelope."""
    response = await client.get("/v1/memories/does-not-exist")

    assert response.status_code == 404
    assert _error(response.json())["type"] == "not_found"


# --- Update ----------------------------------------------------------------


async def test_patch_content_reembeds_and_bumps_updated_at(client: httpx.AsyncClient) -> None:
    """Editing content marks the vector stale and bumps updated_at (section 1.1)."""
    memory_id = await _seed(client, "Old wording.", "global")
    before = (await client.get(f"/v1/memories/{memory_id}")).json()

    response = await client.patch(
        f"/v1/memories/{memory_id}",
        json={"content": "New wording."},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["content"] == "New wording."
    # A content edit resets embedding_model to empty so the re-embed sweep finds it.
    assert body["embedding_model"] == ""
    assert body["updated_at"] > before["updated_at"]


async def test_patch_pinned(client: httpx.AsyncClient) -> None:
    """Pinning a memory round-trips through the patch."""
    memory_id = await _seed(client, "Keep me.", "global")

    response = await client.patch(f"/v1/memories/{memory_id}", json={"pinned": True})

    assert response.status_code == 200
    assert response.json()["pinned"] is True


async def test_patch_scope_to_project(client: httpx.AsyncClient, work_project: str) -> None:
    """Moving a global memory into a project changes scope and project together."""
    memory_id = await _seed(client, "Was global.", "global")

    response = await client.patch(
        f"/v1/memories/{memory_id}",
        json={"scope": "project", "project_id": work_project},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "project"
    assert body["project_id"] == work_project


async def test_patch_scope_to_global_clears_project(
    client: httpx.AsyncClient, work_project: str
) -> None:
    """Moving a project memory to global drops its project id (spec section 1.1)."""
    memory_id = await _seed(client, "Was work.", "project", project_id=work_project)

    response = await client.patch(f"/v1/memories/{memory_id}", json={"scope": "global"})

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "global"
    assert body["project_id"] is None


async def test_patch_project_scope_without_project_id_is_422(client: httpx.AsyncClient) -> None:
    """Flipping to project scope without a project id is a coupling 422."""
    memory_id = await _seed(client, "Was global.", "global")

    response = await client.patch(f"/v1/memories/{memory_id}", json={"scope": "project"})

    assert response.status_code == 422
    assert _error(response.json())["code"] == "scope_project_coupled"


async def test_patch_unknown_memory_is_404(client: httpx.AsyncClient) -> None:
    """Patching an unknown id is a 404, not a 500 from the store KeyError."""
    response = await client.patch("/v1/memories/nope", json={"pinned": True})

    assert response.status_code == 404
    assert _error(response.json())["type"] == "not_found"


async def test_patch_rejects_client_embedding(client: httpx.AsyncClient) -> None:
    """A client-sent embedding on edit is rejected with the documented code."""
    memory_id = await _seed(client, "Fact.", "global")

    response = await client.patch(
        f"/v1/memories/{memory_id}",
        json={"embedding": [0.1, 0.2]},
    )

    assert response.status_code == 422
    assert _error(response.json())["code"] == "embedding_not_accepted"


async def test_patch_overlong_content_is_422(client: httpx.AsyncClient) -> None:
    """A content edit past the bound is a 422 with the store's code."""
    memory_id = await _seed(client, "Fine.", "global")

    response = await client.patch(
        f"/v1/memories/{memory_id}",
        json={"content": "x" * 2001},
    )

    assert response.status_code == 422
    error = _error(response.json())
    assert error["code"] == "content_too_long"
    assert error["param"] == "content"


# --- Delete ----------------------------------------------------------------


async def test_delete_memory(client: httpx.AsyncClient) -> None:
    """A delete returns 204 and the memory is gone afterward."""
    memory_id = await _seed(client, "Forget me.", "global")

    response = await client.delete(f"/v1/memories/{memory_id}")

    assert response.status_code == 204
    assert (await client.get(f"/v1/memories/{memory_id}")).status_code == 404


async def test_delete_unknown_memory_is_404(client: httpx.AsyncClient) -> None:
    """Deleting an unknown id is a 404, consistent with get and patch."""
    response = await client.delete("/v1/memories/does-not-exist")

    assert response.status_code == 404
    assert _error(response.json())["type"] == "not_found"


async def test_delete_removes_the_vector_index_entry(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forgetting a memory drops its vector, so it can no longer be recalled.

    This is the forget-removes-vector integration criterion (memory.md sections
    3.6, 8): with the write path wired to a shared index, a create indexes the
    content and the DELETE must pull the vector, not just the row.
    """
    embedder = DeterministicEmbedder()
    index = InMemoryVectorIndex()
    monkeypatch.setattr(
        "orchestrator.main.memory_store",
        InMemoryMemoryStore(embedder=embedder, index=index),
    )

    created = await client.post(
        "/v1/memories",
        json={"content": "Deploy window is Tuesdays after 6pm.", "scope": "global"},
    )
    assert created.status_code == 201
    memory_id = created.json()["id"]

    # The created memory is recallable: its own content vector finds it in the index.
    query = embedder.embed(["Deploy window is Tuesdays after 6pm."])[0]
    before = index.query(query, project_id=None, top_k=10)
    assert [hit.memory_id for hit in before] == [memory_id]

    response = await client.delete(f"/v1/memories/{memory_id}")

    assert response.status_code == 204
    # The vector is gone with the row, so recall over the index returns nothing.
    after = index.query(query, project_id=None, top_k=10)
    assert after == []


# --- Open chats forget an edited or deleted memory ----------------------------


@pytest.fixture
def recall_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run with memory recall on, so a turn's note can carry a memory."""
    monkeypatch.setattr("orchestrator.main._memory_retriever", object())


@pytest.fixture
def recall_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run with memory recall off, so no note carries a memory."""
    monkeypatch.setattr("orchestrator.main._memory_retriever", None)


def _remember_a_note() -> None:
    """Put one note in the production turn-note memo, as an open chat's turn would."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES
    from orchestrator.turn_notes import turn_note_key

    _DEFAULT_TURN_NOTES.put(
        turn_note_key("chat-1", 0, "what units?"),
        "[Sotto: Reply will be shown on screen.\nRelated memories:\n- Prefers metric.]",
    )


def _memo_size() -> int:
    """How many notes the production turn-note memo holds."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES

    return len(_DEFAULT_TURN_NOTES)


@pytest.mark.usefixtures("recall_on")
async def test_creating_a_memory_keeps_the_turn_note_memo(client: httpx.AsyncClient) -> None:
    """A new memory is in no remembered note, so open chats keep their cached notes.

    The capture flow confirms each captured memory with this route, so clearing here
    would make every open chat's next turn cold for nothing.
    """
    _remember_a_note()

    response = await client.post(
        "/v1/memories", json={"content": "Bakes on Sundays.", "scope": "global"}
    )

    assert response.status_code == 201
    assert _memo_size() == 1


@pytest.mark.usefixtures("recall_on")
async def test_editing_a_memory_clears_the_turn_note_memo(client: httpx.AsyncClient) -> None:
    """An edited memory must not keep riding the earlier messages of an open chat."""
    created = await client.post(
        "/v1/memories", json={"content": "Prefers metric.", "scope": "global"}
    )
    _remember_a_note()

    response = await client.patch(
        f"/v1/memories/{created.json()['id']}", json={"content": "Prefers imperial."}
    )

    assert response.status_code == 200
    assert _memo_size() == 0


@pytest.mark.usefixtures("recall_on")
async def test_deleting_a_memory_clears_the_turn_note_memo(client: httpx.AsyncClient) -> None:
    """A forgotten memory must not keep riding the earlier messages of an open chat."""
    created = await client.post(
        "/v1/memories", json={"content": "Prefers metric.", "scope": "global"}
    )
    _remember_a_note()

    response = await client.delete(f"/v1/memories/{created.json()['id']}")

    assert response.status_code == 204
    assert _memo_size() == 0


@pytest.mark.usefixtures("recall_off")
async def test_editing_or_deleting_a_memory_with_recall_off_keeps_the_turn_note_memo(
    client: httpx.AsyncClient,
) -> None:
    """With recall off no note carries a memory, so a memory change touches none."""
    edited = await client.post(
        "/v1/memories", json={"content": "Prefers metric.", "scope": "global"}
    )
    deleted = await client.post(
        "/v1/memories", json={"content": "Bakes on Sundays.", "scope": "global"}
    )
    _remember_a_note()

    patched = await client.patch(
        f"/v1/memories/{edited.json()['id']}", json={"content": "Prefers imperial."}
    )
    gone = await client.delete(f"/v1/memories/{deleted.json()['id']}")

    assert (patched.status_code, gone.status_code) == (200, 204)
    assert _memo_size() == 1


@pytest.mark.usefixtures("recall_on")
async def test_a_refused_memory_write_keeps_the_turn_note_memo(
    client: httpx.AsyncClient,
) -> None:
    """Nothing changed, so open chats keep their cached notes."""
    _remember_a_note()

    missing = await client.delete("/v1/memories/00000000-0000-0000-0000-000000000000")
    invalid = await client.patch(
        "/v1/memories/00000000-0000-0000-0000-000000000000", json={"content": "x"}
    )

    assert (missing.status_code, invalid.status_code) == (404, 404)
    assert _memo_size() == 1


@pytest.mark.usefixtures("recall_on")
async def test_deleting_a_project_with_memories_clears_the_turn_note_memo(
    client: httpx.AsyncClient, work_project: str
) -> None:
    """The project delete cascades to its memories, so open chats forget them too."""
    await client.post(
        "/v1/memories",
        json={"content": "Deploy on Tuesdays.", "scope": "project", "project_id": work_project},
    )
    _remember_a_note()

    response = await client.delete(f"/v1/projects/{work_project}")

    assert response.status_code == 204
    assert _memo_size() == 0


@pytest.mark.usefixtures("recall_off")
async def test_deleting_a_project_with_memories_and_recall_off_keeps_the_turn_note_memo(
    client: httpx.AsyncClient, work_project: str
) -> None:
    """With recall off no note carries the project's memories, so none needs a clear."""
    await client.post(
        "/v1/memories",
        json={"content": "Deploy on Tuesdays.", "scope": "project", "project_id": work_project},
    )
    _remember_a_note()

    response = await client.delete(f"/v1/projects/{work_project}")

    assert response.status_code == 204
    assert _memo_size() == 1


@pytest.mark.usefixtures("recall_on")
async def test_deleting_a_project_without_memories_keeps_the_turn_note_memo(
    client: httpx.AsyncClient, work_project: str
) -> None:
    """No memory went, so no open chat needs a fresh note."""
    _remember_a_note()

    response = await client.delete(f"/v1/projects/{work_project}")

    assert response.status_code == 204
    assert _memo_size() == 1
