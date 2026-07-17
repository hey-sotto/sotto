# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the projects/chats/messages REST surface (data-and-rest.md section 4).

These exercise the HTTP handlers against a fresh in-memory ``ChatStore`` per test,
covering the documented happy paths, project scoping, pagination, and the error
cases. The error envelope is the api.md OpenAI shape (``{"error": {...}}``), which
the app installs globally; see the PR note on the data-and-rest.md section 4.10
reconciliation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.main import app
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore, Message


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(params=["memory", "sqlite"], autouse=True)
def isolated_store(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[ChatStore]:
    """Swap the process store for a fresh, isolated one per test.

    Runs every REST test against both backends: the in-memory store and a
    migrated on-disk SQLite store, so the HTTP layer is exercised end to end
    against SQLite (the acceptance criterion) and not just the dict backend.

    Returns:
        The fresh store backing the app for this test.
    """
    if request.param == "memory":
        fresh: ChatStore = build_store("memory")
    else:
        db = tmp_path_factory.mktemp("rest") / "rest.db"
        fresh = build_store(f"sqlite+pysqlite:///{db}")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    yield fresh


def _error(body: dict) -> dict:
    """Return the error envelope from a response body, asserting its shape."""
    assert "error" in body, body
    return body["error"]


# --- Projects --------------------------------------------------------------


async def test_create_project_minimal(client: httpx.AsyncClient) -> None:
    """A name-only create returns 201 with the documented defaults."""
    response = await client.post("/v1/projects", json={"name": "Planning Work"})

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Planning Work"
    assert body["instructions"] is None
    assert body["tool_overrides"] == {}
    assert body["memory_overrides"] == {}
    assert isinstance(body["id"], str) and len(body["id"]) == 36
    assert isinstance(body["created_at"], (int, float))


async def test_create_project_full(client: httpx.AsyncClient) -> None:
    """All fields round-trip through create."""
    response = await client.post(
        "/v1/projects",
        json={
            "name": "Home",
            "instructions": "Be concise.",
            "tool_overrides": {"send_sms": True, "calendar": False},
            "memory_overrides": {"enabled": True, "top_k": 3},
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["instructions"] == "Be concise."
    assert body["tool_overrides"] == {"send_sms": True, "calendar": False}
    assert body["memory_overrides"] == {"enabled": True, "top_k": 3}


async def test_create_project_memory_overrides_survive_get(client: httpx.AsyncClient) -> None:
    """The per-project controls round-trip through create and a later GET (#65)."""
    created = await client.post(
        "/v1/projects",
        json={"name": "Work", "memory_overrides": {"enabled": False, "min_similarity": 0.8}},
    )
    assert created.status_code == 201
    project_id = created.json()["id"]

    fetched = await client.get(f"/v1/projects/{project_id}")

    assert fetched.status_code == 200
    assert fetched.json()["memory_overrides"] == {"enabled": False, "min_similarity": 0.8}


async def test_create_project_invalid_memory_override_is_422(client: httpx.AsyncClient) -> None:
    """An out-of-range knob is a 422 with the knob's stable code, not a 500."""
    response = await client.post(
        "/v1/projects",
        json={"name": "Bad", "memory_overrides": {"min_similarity": 2.0}},
    )

    assert response.status_code == 422
    error = _error(response.json())
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "min_similarity_out_of_range"


async def test_create_project_wrong_typed_memory_override_is_422(client: httpx.AsyncClient) -> None:
    """A wrong JSON type for a knob is a clean 422, never a 500 from a comparison."""
    response = await client.post(
        "/v1/projects",
        json={"name": "Bad", "memory_overrides": {"top_k": "lots"}},
    )

    assert response.status_code == 422
    assert _error(response.json())["code"] == "top_k_type"


async def test_create_project_trims_name(client: httpx.AsyncClient) -> None:
    """Leading and trailing whitespace is trimmed before persistence."""
    response = await client.post("/v1/projects", json={"name": "  Spaced  "})

    assert response.status_code == 201
    assert response.json()["name"] == "Spaced"


async def test_create_project_missing_name_is_422(client: httpx.AsyncClient) -> None:
    """A missing name fails schema validation with 422."""
    response = await client.post("/v1/projects", json={})

    assert response.status_code == 422
    assert _error(response.json())["type"] == "invalid_request_error"


async def test_create_project_blank_name_is_422(client: httpx.AsyncClient) -> None:
    """A whitespace-only name trims to empty and fails the 1-char minimum."""
    response = await client.post("/v1/projects", json={"name": "   "})

    assert response.status_code == 422


async def test_create_project_overlong_name_is_422(client: httpx.AsyncClient) -> None:
    """A name longer than 200 chars after trim fails validation."""
    response = await client.post("/v1/projects", json={"name": "x" * 201})

    assert response.status_code == 422


async def test_create_project_extra_field_is_422(client: httpx.AsyncClient) -> None:
    """Unknown fields are rejected on write paths (data-and-rest.md 2.3)."""
    response = await client.post("/v1/projects", json={"name": "ok", "surprise": "nope"})

    assert response.status_code == 422


async def test_get_project_round_trip(client: httpx.AsyncClient) -> None:
    """A created project is byte-for-byte readable by id."""
    created = (await client.post("/v1/projects", json={"name": "Planning"})).json()

    fetched = await client.get(f"/v1/projects/{created['id']}")

    assert fetched.status_code == 200
    assert fetched.json() == created


async def test_get_unknown_project_is_404(client: httpx.AsyncClient) -> None:
    """An unknown project id returns 404 in the error envelope."""
    response = await client.get("/v1/projects/does-not-exist")

    assert response.status_code == 404
    assert _error(response.json())["type"] == "not_found"


async def test_list_projects_most_recent_first(client: httpx.AsyncClient) -> None:
    """Projects list newest first."""
    first = (await client.post("/v1/projects", json={"name": "first"})).json()
    second = (await client.post("/v1/projects", json={"name": "second"})).json()

    response = await client.get("/v1/projects")

    assert response.status_code == 200
    body = response.json()
    assert body["next_cursor"] is None
    ids = [p["id"] for p in body["items"]]
    assert ids == [second["id"], first["id"]]


async def test_list_projects_pagination(client: httpx.AsyncClient) -> None:
    """Following the cursor reproduces the full ordered list with no gaps."""
    for i in range(5):
        await client.post("/v1/projects", json={"name": f"p{i}"})

    page1 = (await client.get("/v1/projects", params={"limit": 2})).json()
    assert len(page1["items"]) == 2
    assert page1["next_cursor"] is not None

    page2 = (
        await client.get("/v1/projects", params={"limit": 2, "cursor": page1["next_cursor"]})
    ).json()
    assert len(page2["items"]) == 2

    page3 = (
        await client.get("/v1/projects", params={"limit": 2, "cursor": page2["next_cursor"]})
    ).json()
    assert len(page3["items"]) == 1
    assert page3["next_cursor"] is None

    seen = [p["id"] for p in page1["items"] + page2["items"] + page3["items"]]
    assert len(seen) == len(set(seen)) == 5


async def test_list_empty_projects(client: httpx.AsyncClient) -> None:
    """An empty store lists no projects without error."""
    response = await client.get("/v1/projects")

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_list_projects_bad_cursor_is_400(client: httpx.AsyncClient) -> None:
    """A cursor that does not decode yields 400 invalid cursor."""
    response = await client.get("/v1/projects", params={"cursor": "!!!not-base64!!!"})

    assert response.status_code == 400
    assert _error(response.json())["code"] == "invalid_cursor"


@pytest.mark.parametrize("limit", [0, 201, -5])
async def test_list_projects_bad_limit_is_400(client: httpx.AsyncClient, limit: int) -> None:
    """An out-of-range limit yields 400 (data-and-rest.md 4.10)."""
    response = await client.get("/v1/projects", params={"limit": limit})

    assert response.status_code == 400
    assert _error(response.json())["code"] == "invalid_limit"


# --- Chats -----------------------------------------------------------------


async def test_create_chat_in_project(client: httpx.AsyncClient) -> None:
    """A chat created in a project carries that project id."""
    project = (await client.post("/v1/projects", json={"name": "P"})).json()

    response = await client.post(
        "/v1/chats", json={"project_id": project["id"], "title": "Launch?"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["project_id"] == project["id"]
    assert body["title"] == "Launch?"
    assert "messages" not in body


async def test_create_project_less_chat(client: httpx.AsyncClient) -> None:
    """An omitted project_id creates a project-less chat."""
    response = await client.post("/v1/chats", json={})

    assert response.status_code == 201
    body = response.json()
    assert body["project_id"] is None
    assert body["title"] is None


async def test_create_chat_unknown_project_is_404(client: httpx.AsyncClient) -> None:
    """A chat referencing a missing project returns 404 naming project_id."""
    response = await client.post("/v1/chats", json={"project_id": "nope"})

    assert response.status_code == 404
    error = _error(response.json())
    assert error["type"] == "not_found"
    assert error["param"] == "project_id"
    assert error["message"] == "unknown project: nope"


async def test_get_chat_round_trip(client: httpx.AsyncClient) -> None:
    """A created chat is readable by id, with no messages embedded."""
    created = (await client.post("/v1/chats", json={"title": "t"})).json()

    fetched = await client.get(f"/v1/chats/{created['id']}")

    assert fetched.status_code == 200
    assert fetched.json() == created
    assert "messages" not in fetched.json()


async def test_get_unknown_chat_is_404(client: httpx.AsyncClient) -> None:
    """An unknown chat id returns 404."""
    response = await client.get("/v1/chats/nope")

    assert response.status_code == 404


async def test_list_chats_filtered_by_project(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """The project_id filter scopes the chat list to one project."""
    p1 = (await client.post("/v1/projects", json={"name": "one"})).json()
    p2 = (await client.post("/v1/projects", json={"name": "two"})).json()
    c1 = (await client.post("/v1/chats", json={"project_id": p1["id"]})).json()
    await client.post("/v1/chats", json={"project_id": p2["id"]})
    loose = (await client.post("/v1/chats", json={})).json()

    scoped = (await client.get("/v1/chats", params={"project_id": p1["id"]})).json()
    assert [c["id"] for c in scoped["items"]] == [c1["id"]]
    # Every item on the scoped page belongs to the requested project (4.5).
    assert all(c["project_id"] == p1["id"] for c in scoped["items"])

    project_less = (await client.get("/v1/chats", params={"project_id": "none"})).json()
    assert [c["id"] for c in project_less["items"]] == [loose["id"]]
    assert all(c["project_id"] is None for c in project_less["items"])

    everything = (await client.get("/v1/chats")).json()
    assert len(everything["items"]) == 3
    # The unfiltered list spans both projects and the loose chat.
    assert {c["project_id"] for c in everything["items"]} == {p1["id"], p2["id"], None}


async def test_list_chats_most_recent_first(client: httpx.AsyncClient) -> None:
    """Chats list newest first."""
    first = (await client.post("/v1/chats", json={})).json()
    second = (await client.post("/v1/chats", json={})).json()

    body = (await client.get("/v1/chats")).json()

    assert [c["id"] for c in body["items"]] == [second["id"], first["id"]]


# --- Delete / rename chats -------------------------------------------------


async def test_delete_chat_removes_it(client: httpx.AsyncClient, isolated_store: ChatStore) -> None:
    """DELETE removes the chat and its messages and drops it from the list."""
    chat = (await client.post("/v1/chats", json={"title": "temp"})).json()
    isolated_store.append_message(chat["id"], Message(role="user", content="hi", created_at=1.0))

    response = await client.delete(f"/v1/chats/{chat['id']}")

    assert response.status_code == 204
    assert not response.content
    assert (await client.get(f"/v1/chats/{chat['id']}")).status_code == 404
    listed = (await client.get("/v1/chats")).json()
    assert chat["id"] not in {c["id"] for c in listed["items"]}
    assert (await client.get(f"/v1/chats/{chat['id']}/messages")).status_code == 404


async def test_delete_unknown_chat_is_404(client: httpx.AsyncClient) -> None:
    """Deleting a missing chat returns 404 naming chat_id."""
    response = await client.delete("/v1/chats/nope")

    assert response.status_code == 404
    error = _error(response.json())
    assert error["type"] == "not_found"
    assert error["param"] == "chat_id"
    assert error["message"] == "unknown chat: nope"


async def test_rename_chat_updates_title(client: httpx.AsyncClient) -> None:
    """PATCH updates the chat title and the change is visible on a re-get."""
    chat = (await client.post("/v1/chats", json={"title": "old"})).json()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"title": "new"})

    assert response.status_code == 200
    assert response.json()["title"] == "new"
    assert (await client.get(f"/v1/chats/{chat['id']}")).json()["title"] == "new"


async def test_rename_chat_trims_title(client: httpx.AsyncClient) -> None:
    """PATCH trims surrounding whitespace, matching create's trim behavior."""
    chat = (await client.post("/v1/chats", json={})).json()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"title": "  spaced  "})

    assert response.status_code == 200
    assert response.json()["title"] == "spaced"


async def test_rename_chat_can_clear_title(client: httpx.AsyncClient) -> None:
    """A null title clears a chat's title."""
    chat = (await client.post("/v1/chats", json={"title": "old"})).json()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"title": None})

    assert response.status_code == 200
    assert response.json()["title"] is None


async def test_rename_unknown_chat_is_404(client: httpx.AsyncClient) -> None:
    """Renaming a missing chat returns 404 naming chat_id."""
    response = await client.patch("/v1/chats/nope", json={"title": "x"})

    assert response.status_code == 404
    error = _error(response.json())
    assert error["param"] == "chat_id"
    assert error["message"] == "unknown chat: nope"


async def test_rename_chat_overlong_title_is_422(client: httpx.AsyncClient) -> None:
    """A title over 200 chars fails validation."""
    chat = (await client.post("/v1/chats", json={})).json()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"title": "x" * 201})

    assert response.status_code == 422


async def test_rename_chat_extra_field_is_422(client: httpx.AsyncClient) -> None:
    """An unexpected body field is rejected (extra='forbid')."""
    chat = (await client.post("/v1/chats", json={})).json()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"surprise": "nope"})

    assert response.status_code == 422


# --- Messages --------------------------------------------------------------


async def test_list_messages_chronological(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """Messages list oldest first, top to bottom through the conversation."""
    chat = (await client.post("/v1/chats", json={})).json()
    isolated_store.append_message(chat["id"], Message(role="user", content="hi", created_at=1.0))
    isolated_store.append_message(
        chat["id"], Message(role="assistant", content="hello", created_at=2.0)
    )

    response = await client.get(f"/v1/chats/{chat['id']}/messages")

    assert response.status_code == 200
    body = response.json()
    contents = [m["content"] for m in body["items"]]
    assert contents == ["hi", "hello"]
    assert body["items"][0]["chat_id"] == chat["id"]
    assert body["items"][0]["role"] == "user"


async def test_list_messages_unknown_chat_is_404(client: httpx.AsyncClient) -> None:
    """Listing messages of a missing chat returns 404."""
    response = await client.get("/v1/chats/nope/messages")

    assert response.status_code == 404
    assert _error(response.json())["type"] == "not_found"


async def test_list_messages_empty_chat(client: httpx.AsyncClient) -> None:
    """A chat with no messages lists an empty page."""
    chat = (await client.post("/v1/chats", json={})).json()

    response = await client.get(f"/v1/chats/{chat['id']}/messages")

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_list_messages_pagination(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """Paging messages reproduces the chronological order with no gaps."""
    chat = (await client.post("/v1/chats", json={})).json()
    for i in range(5):
        isolated_store.append_message(
            chat["id"], Message(role="user", content=f"m{i}", created_at=float(i))
        )

    page1 = (await client.get(f"/v1/chats/{chat['id']}/messages", params={"limit": 2})).json()
    assert [m["content"] for m in page1["items"]] == ["m0", "m1"]
    assert page1["next_cursor"] is not None

    page2 = (
        await client.get(
            f"/v1/chats/{chat['id']}/messages",
            params={"limit": 2, "cursor": page1["next_cursor"]},
        )
    ).json()
    assert [m["content"] for m in page2["items"]] == ["m2", "m3"]


# --- OpenAPI ---------------------------------------------------------------


async def test_openapi_reflects_new_routes(client: httpx.AsyncClient) -> None:
    """The generated OpenAPI schema documents every new route."""
    schema = (await client.get("/openapi.json")).json()
    paths = schema["paths"]

    assert "/v1/projects" in paths
    assert "post" in paths["/v1/projects"] and "get" in paths["/v1/projects"]
    assert "/v1/projects/{project_id}" in paths
    assert "/v1/chats" in paths
    assert "/v1/chats/{chat_id}" in paths
    assert "/v1/chats/{chat_id}/messages" in paths
