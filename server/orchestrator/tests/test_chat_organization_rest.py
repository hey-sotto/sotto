# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""REST tests for chat organization: pins, hidden voice chats, sharing, moves, notes.

These drive the HTTP layer (data-and-rest.md sections 3 and 4) over the Task 1
store, against both the in-memory and the SQLite backend through the fixtures
``test_rest`` already defines. The store's own rules (what a move clears, the
lock order) are pinned by the store contract suite; these pin the REST shapes,
the presence-keyed PATCH, and the error envelope.
"""

# ruff: noqa: F811

from __future__ import annotations

import asyncio

import httpx
import pytest

from orchestrator import main
from orchestrator.project_notes import NOTES_TOKEN_CAP, estimate_tokens, render_notes_block
from orchestrator.store import ChatStore, ProjectNote

# The fixtures are shared with test_rest so both files run against the same
# fresh store per test and backend. Every test then takes one as a parameter,
# which ruff reads as redefining the import, hence the file-wide F811 waiver.
from test_rest import client, isolated_memory_store, isolated_store  # noqa: F401


def _error(body: dict) -> dict:
    """Return the error envelope from a response body, asserting its shape."""
    assert "error" in body, body
    return body["error"]


def _note(
    content: str, *, created_at: float, deleted: bool = False, note_id: str = ""
) -> ProjectNote:
    """Build a ProjectNote for the renderer tests."""
    return ProjectNote(
        id=note_id or content,
        project_id="p",
        chat_id=None,
        content=content,
        created_at=created_at,
        updated_at=created_at,
        deleted=deleted,
    )


# --- project_notes helpers ----------------------------------------------------


def test_estimate_tokens_rounds_up_a_quarter_of_the_characters() -> None:
    """Characters over four, rounded up; nothing costs nothing."""
    assert estimate_tokens("") == 0
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_render_notes_block_lists_live_notes_oldest_first() -> None:
    """The block is a heading and one bullet per live note, oldest first."""
    notes = [
        _note("second", created_at=2.0),
        _note("gone", created_at=1.5, deleted=True),
        _note("first", created_at=1.0),
    ]

    assert render_notes_block(notes) == "## Project notes\n- first\n- second"


def test_render_notes_block_is_none_without_live_notes() -> None:
    """No notes, or only tombstones, render no block at all."""
    assert render_notes_block([]) is None
    assert render_notes_block([_note("gone", created_at=1.0, deleted=True)]) is None


def test_notes_token_cap() -> None:
    """The cap the meter reports is 600 tokens."""
    assert NOTES_TOKEN_CAP == 600


# --- Chat fields -----------------------------------------------------------------


async def _project(client: httpx.AsyncClient, name: str = "Launch") -> dict:
    """Create a project over REST and return its body."""
    response = await client.post("/v1/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()


async def _chat(client: httpx.AsyncClient, project_id: str | None = None) -> dict:
    """Create a chat over REST and return its body."""
    response = await client.post("/v1/chats", json={"project_id": project_id})
    assert response.status_code == 201
    return response.json()


async def test_chat_out_carries_the_organization_fields(client: httpx.AsyncClient) -> None:
    """A new chat reports its origin, flags, activity time and turn count."""
    chat = await _chat(client)

    assert chat["origin"] == "app"
    assert chat["hidden"] is False
    assert chat["pinned"] is False
    assert chat["shared"] is False
    assert chat["last_activity_at"] == chat["created_at"]
    assert chat["user_turns"] == 0


async def test_patch_pin_and_unpin(client: httpx.AsyncClient) -> None:
    """Pinning and unpinning round-trip, and a pin leaves the title alone."""
    chat = (await client.post("/v1/chats", json={"title": "Keep me"})).json()

    pinned = await client.patch(f"/v1/chats/{chat['id']}", json={"pinned": True})
    assert pinned.status_code == 200
    assert pinned.json()["pinned"] is True
    assert pinned.json()["title"] == "Keep me"
    assert (await client.get(f"/v1/chats/{chat['id']}")).json()["pinned"] is True

    unpinned = await client.patch(f"/v1/chats/{chat['id']}", json={"pinned": False})
    assert unpinned.status_code == 200
    assert unpinned.json()["pinned"] is False
    assert unpinned.json()["title"] == "Keep me"


async def test_patch_hidden_false_promotes(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Keep on a hidden voice chat moves it into the chat list."""
    chat = isolated_store.create_chat(origin="wake", hidden=True)

    response = await client.patch(f"/v1/chats/{chat.id}", json={"hidden": False})

    assert response.status_code == 200
    assert response.json()["hidden"] is False
    assert response.json()["origin"] == "wake"
    assert isolated_store.get_chat(chat.id).hidden is False


async def test_patch_hidden_true_is_422(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """A chat can be promoted but never hidden again by a client."""
    chat = await _chat(client)

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"hidden": True})

    assert response.status_code == 422
    assert _error(response.json())["param"] == "hidden"
    assert isolated_store.get_chat(chat["id"]).hidden is False


@pytest.mark.parametrize("field", ["pinned", "hidden", "shared"])
async def test_patch_null_flag_is_422(client: httpx.AsyncClient, field: str) -> None:
    """A flag is set or left alone; null is not a value for it."""
    chat = await _chat(client)

    response = await client.patch(f"/v1/chats/{chat['id']}", json={field: None})

    assert response.status_code == 422
    assert _error(response.json())["param"] == field


async def test_patch_flags_leave_the_title_and_title_leaves_the_flags(
    client: httpx.AsyncClient,
) -> None:
    """The PATCH keys on presence: an omitted field is left alone."""
    chat = (await client.post("/v1/chats", json={"title": "Plans"})).json()
    await client.patch(f"/v1/chats/{chat['id']}", json={"pinned": True})

    renamed = await client.patch(f"/v1/chats/{chat['id']}", json={"title": "Better plans"})

    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Better plans"
    assert renamed.json()["pinned"] is True


async def test_patch_empty_body_still_clears_the_title(client: httpx.AsyncClient) -> None:
    """An empty body keeps its old meaning (a clear), which the Mac's rename relies on."""
    chat = (await client.post("/v1/chats", json={"title": "Plans"})).json()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={})

    assert response.status_code == 200
    assert response.json()["title"] is None


async def test_patch_shared_requires_non_default_project(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Only a chat in a real project can be shared: 409 for the default or none."""
    default = main._default_project()
    in_default = isolated_store.create_chat(default.id)
    loose = await _chat(client)

    for chat_id in (in_default.id, loose["id"]):
        response = await client.patch(f"/v1/chats/{chat_id}", json={"shared": True})

        assert response.status_code == 409
        error = _error(response.json())
        assert error["code"] == "chat_not_in_project"
        assert error["type"] == "invalid_request_error"
        assert error["param"] == "shared"
        assert isolated_store.get_chat(chat_id).shared is False


async def test_patch_shared_in_a_project(client: httpx.AsyncClient) -> None:
    """A chat in a project can be made shared and private again."""
    project = await _project(client)
    chat = await _chat(client, project["id"])

    shared = await client.patch(f"/v1/chats/{chat['id']}", json={"shared": True})
    assert shared.status_code == 200
    assert shared.json()["shared"] is True

    private = await client.patch(f"/v1/chats/{chat['id']}", json={"shared": False})
    assert private.status_code == 200
    assert private.json()["shared"] is False


async def test_patch_move_and_share_in_one_call(client: httpx.AsyncClient) -> None:
    """Sharing is checked against the project the same call moves the chat into."""
    project = await _project(client)
    chat = await _chat(client)

    response = await client.patch(
        f"/v1/chats/{chat['id']}", json={"project_id": project["id"], "shared": True}
    )

    assert response.status_code == 200
    assert response.json()["project_id"] == project["id"]
    assert response.json()["shared"] is True


async def test_patch_move_out_and_share_in_one_call_is_409(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Moving a chat to the default project and sharing it at once is refused whole."""
    project = await _project(client)
    chat = await _chat(client, project["id"])
    default = main._default_project()

    response = await client.patch(
        f"/v1/chats/{chat['id']}", json={"project_id": default.id, "shared": True}
    )

    assert response.status_code == 409
    assert isolated_store.get_chat(chat["id"]).project_id == project["id"]


async def test_patch_move_resets_shared_and_drops_notes(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """A shared chat moved to another project turns private and its notes go."""
    old = await _project(client, "Old")
    new = await _project(client, "New")
    chat = await _chat(client, old["id"])
    await client.patch(f"/v1/chats/{chat['id']}", json={"shared": True})
    isolated_store.add_note(old["id"], chat["id"], "the launch is in May")

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"project_id": new["id"]})

    assert response.status_code == 200
    assert response.json()["project_id"] == new["id"]
    assert response.json()["shared"] is False
    notes = (await client.get(f"/v1/projects/{old['id']}/notes")).json()
    assert notes["notes"] == []
    assert isolated_store.list_notes(old["id"], include_deleted=True) == []


async def test_patch_move_to_the_default_project_takes_it_out(
    client: httpx.AsyncClient,
) -> None:
    """Naming the default project moves a chat out of its project."""
    project = await _project(client)
    chat = await _chat(client, project["id"])
    default = main._default_project()

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"project_id": default.id})

    assert response.status_code == 200
    assert response.json()["project_id"] == default.id


async def test_patch_move_to_null_takes_it_out_too(client: httpx.AsyncClient) -> None:
    """A null project_id is the same move, into the default project, never project-less.

    A project-less chat cannot take a turn (the turn resolves the default project and
    then refuses a chat outside it), so a move out lands where a turn can reach it.
    """
    project = await _project(client)
    chat = await _chat(client, project["id"])

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"project_id": None})

    assert response.status_code == 200
    assert response.json()["project_id"] == main._default_project().id


async def test_patch_move_to_an_unknown_project_is_404(client: httpx.AsyncClient) -> None:
    """A move into a project that does not exist names project_id."""
    chat = await _chat(client)

    response = await client.patch(f"/v1/chats/{chat['id']}", json={"project_id": "nope"})

    assert response.status_code == 404
    error = _error(response.json())
    assert error["param"] == "project_id"
    assert error["message"] == "unknown project: nope"


async def test_patch_unknown_chat_with_flags_is_404(client: httpx.AsyncClient) -> None:
    """A flag change on a missing chat is the same 404 a rename gets."""
    response = await client.patch("/v1/chats/nope", json={"pinned": True})

    assert response.status_code == 404
    error = _error(response.json())
    assert error["param"] == "chat_id"
    assert error["message"] == "unknown chat: nope"


async def test_concurrent_patch_last_write_wins(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Two devices patching one chat at once both get a 200, and one write wins whole."""
    project = await _project(client)
    for _ in range(5):
        chat = await _chat(client, project["id"])
        url = f"/v1/chats/{chat['id']}"
        on, off = await asyncio.gather(
            client.patch(url, json={"pinned": True, "shared": True}),
            client.patch(url, json={"pinned": False, "shared": False}),
        )

        assert on.status_code == 200
        assert off.status_code == 200
        stored = isolated_store.get_chat(chat["id"])
        assert (stored.pinned, stored.shared) in {(True, True), (False, False)}


# --- Listing ---------------------------------------------------------------------


async def test_list_chats_hidden_filter_and_order(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """hidden=true lists the voice commands, hidden=false the rest, newest activity first."""
    older = isolated_store.create_chat()
    newer = isolated_store.create_chat()
    voice = isolated_store.create_chat(origin="wake", hidden=True)
    isolated_store.record_turn(
        older.id, at=newer.created_at + 10, promote_if_app_turn=True, promote_after_user_turns=3
    )

    listed = (await client.get("/v1/chats", params={"hidden": "false"})).json()
    hidden = (await client.get("/v1/chats", params={"hidden": "true"})).json()
    everything = (await client.get("/v1/chats")).json()

    assert [c["id"] for c in listed["items"]] == [older.id, newer.id]
    assert [c["id"] for c in hidden["items"]] == [voice.id]
    assert {c["id"] for c in everything["items"]} == {older.id, newer.id, voice.id}
    assert everything["items"][0]["id"] == older.id


async def test_list_chats_hidden_filter_combines_with_project(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """The hidden filter narrows a project filter rather than replacing it."""
    project = await _project(client)
    inside = isolated_store.create_chat(project["id"], origin="wake", hidden=True)
    isolated_store.create_chat(origin="wake", hidden=True)

    response = await client.get("/v1/chats", params={"hidden": "true", "project_id": project["id"]})

    assert [c["id"] for c in response.json()["items"]] == [inside.id]


async def test_list_chats_bad_hidden_is_422(client: httpx.AsyncClient) -> None:
    """A hidden value that is not a boolean fails validation."""
    response = await client.get("/v1/chats", params={"hidden": "sometimes"})

    assert response.status_code == 422


# --- Projects --------------------------------------------------------------------


async def test_project_out_is_default_flag(client: httpx.AsyncClient) -> None:
    """Exactly the default project carries is_default, in a listing and a get."""
    default = main._default_project()
    other = await _project(client)

    listed = {p["id"]: p["is_default"] for p in (await client.get("/v1/projects")).json()["items"]}
    assert listed == {default.id: True, other["id"]: False}
    assert (await client.get(f"/v1/projects/{default.id}")).json()["is_default"] is True
    assert other["is_default"] is False


async def test_project_out_is_default_before_any_turn_resolved_it(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored default project is flagged even when this process has not cached it yet.

    After a restart nothing has resolved the default until the first turn, but the
    apps list projects first and must still leave the default out.
    """
    stored = isolated_store.create_project(main.DEFAULT_PROJECT_NAME)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)

    listed = (await client.get("/v1/projects")).json()["items"]

    assert [(p["id"], p["is_default"]) for p in listed] == [(stored.id, True)]


async def test_listing_projects_never_creates_the_default(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Reading the flag does not mint a default project as a side effect."""
    other = await _project(client)

    listed = (await client.get("/v1/projects")).json()["items"]

    assert [(p["id"], p["is_default"]) for p in listed] == [(other["id"], False)]


# --- Notes -----------------------------------------------------------------------


async def test_notes_list_groups_fields_and_meter(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Each note names its chat; the meter is the rendered block's token estimate."""
    project = await _project(client)
    first = (
        await client.post("/v1/chats", json={"project_id": project["id"], "title": "Budget"})
    ).json()
    second = await _chat(client, project["id"])
    isolated_store.add_note(project["id"], first["id"], "the budget is fixed")
    isolated_store.add_note(project["id"], second["id"], "launch moved to June")
    isolated_store.add_note(project["id"], None, "written by hand")
    gone = isolated_store.add_note(project["id"], first["id"], "retired")
    isolated_store.tombstone_note(gone.id)

    response = await client.get(f"/v1/projects/{project['id']}/notes")

    assert response.status_code == 200
    body = response.json()
    notes = body["notes"]
    assert [n["content"] for n in notes] == [
        "the budget is fixed",
        "launch moved to June",
        "written by hand",
    ]
    assert [n["chat_id"] for n in notes] == [first["id"], second["id"], None]
    assert [n["chat_title"] for n in notes] == ["Budget", None, None]
    assert all(n["project_id"] == project["id"] for n in notes)
    assert all(n["owner_edited"] is False for n in notes)
    assert all(isinstance(n["created_at"], float) for n in notes)
    assert all(isinstance(n["updated_at"], float) for n in notes)
    live = isolated_store.list_notes(project["id"])
    assert body["tokens_used"] == estimate_tokens(render_notes_block(live) or "")
    assert body["tokens_used"] > 0
    assert body["token_cap"] == NOTES_TOKEN_CAP


async def test_notes_list_of_an_empty_project(client: httpx.AsyncClient) -> None:
    """A project with no notes reports none and an empty meter."""
    project = await _project(client)

    body = (await client.get(f"/v1/projects/{project['id']}/notes")).json()

    assert body == {"notes": [], "tokens_used": 0, "token_cap": NOTES_TOKEN_CAP}


async def test_notes_list_of_an_unknown_project_is_404(client: httpx.AsyncClient) -> None:
    """Notes of a missing project are a 404 naming project_id."""
    response = await client.get("/v1/projects/nope/notes")

    assert response.status_code == 404
    error = _error(response.json())
    assert error["param"] == "project_id"
    assert error["message"] == "unknown project: nope"


async def test_patch_note_sets_owner_edited(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """An owner edit replaces the text, marks the note, and keeps its source chat."""
    project = await _project(client)
    chat = (
        await client.post("/v1/chats", json={"project_id": project["id"], "title": "Budget"})
    ).json()
    note = isolated_store.add_note(project["id"], chat["id"], "the budget is fixed")

    response = await client.patch(f"/v1/notes/{note.id}", json={"content": "  budget is 10k  "})

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == note.id
    assert body["content"] == "budget is 10k"
    assert body["owner_edited"] is True
    assert body["chat_id"] == chat["id"]
    assert body["chat_title"] == "Budget"
    (stored,) = isolated_store.list_notes(project["id"])
    assert stored.content == "budget is 10k"
    assert stored.owner_edited is True


@pytest.mark.parametrize("content", ["", "   ", "x" * 501])
async def test_patch_note_bad_content_is_422(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    content: str,
) -> None:
    """A note is 1..500 characters after trimming."""
    project = await _project(client)
    note = isolated_store.add_note(project["id"], None, "kept")

    response = await client.patch(f"/v1/notes/{note.id}", json={"content": content})

    assert response.status_code == 422
    assert isolated_store.list_notes(project["id"])[0].content == "kept"


async def test_delete_note_tombstones(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """A deleted note leaves the list but stays in the store as a tombstone."""
    project = await _project(client)
    note = isolated_store.add_note(project["id"], None, "retire me")

    response = await client.delete(f"/v1/notes/{note.id}")

    assert response.status_code == 204
    assert not response.content
    assert (await client.get(f"/v1/projects/{project['id']}/notes")).json()["notes"] == []
    (stored,) = isolated_store.list_notes(project["id"], include_deleted=True)
    assert stored.id == note.id
    assert stored.deleted is True
    assert stored.content == "retire me"


async def test_delete_chat_drops_its_notes(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Deleting a chat removes the notes it wrote, and only those."""
    project = await _project(client)
    chat = await _chat(client, project["id"])
    other = await _chat(client, project["id"])
    await client.patch(f"/v1/chats/{chat['id']}", json={"shared": True})
    isolated_store.add_note(project["id"], chat["id"], "from the deleted chat")
    kept = isolated_store.add_note(project["id"], other["id"], "from the other chat")

    response = await client.delete(f"/v1/chats/{chat['id']}")

    assert response.status_code == 204
    notes = (await client.get(f"/v1/projects/{project['id']}/notes")).json()["notes"]
    assert [n["id"] for n in notes] == [kept.id]
    assert [n.id for n in isolated_store.list_notes(project["id"], include_deleted=True)] == [
        kept.id
    ]


async def test_unknown_note_404(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
) -> None:
    """Editing or deleting a missing note, or a tombstone, is a 404 naming note_id."""
    project = await _project(client)
    gone = isolated_store.add_note(project["id"], None, "gone")
    isolated_store.tombstone_note(gone.id)

    for note_id in ("nope", gone.id):
        patched = await client.patch(f"/v1/notes/{note_id}", json={"content": "x"})
        deleted = await client.delete(f"/v1/notes/{note_id}")

        for response in (patched, deleted):
            assert response.status_code == 404
            error = _error(response.json())
            assert error["type"] == "not_found"
            assert error["param"] == "note_id"
            assert error["message"] == f"unknown note: {note_id}"


# --- Warm ------------------------------------------------------------------------


async def test_warm_returns_202(client: httpx.AsyncClient) -> None:
    """Opening a chat asks the Mac to warm its prompt; the answer is an empty 202."""
    chat = await _chat(client)

    response = await client.post(f"/v1/chats/{chat['id']}/warm")

    assert response.status_code == 202
    assert not response.content


async def test_warm_unknown_chat_is_404(client: httpx.AsyncClient) -> None:
    """A warm for a missing chat is the usual chat 404."""
    response = await client.post("/v1/chats/nope/warm")

    assert response.status_code == 404
    assert _error(response.json())["param"] == "chat_id"
