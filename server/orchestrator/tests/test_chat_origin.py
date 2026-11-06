# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the ``X-Sotto-Origin`` completion header and chat promotion (api.md 7.8).

A turn the phone's wake overlay sends carries ``X-Sotto-Origin: wake``, and a chat
such a turn creates starts hidden from the chat list. Every recorded turn counts on
its chat and moves it to the front of the list; a turn without the header on a
hidden chat (the owner came back to it in the app), or the third turn on it, moves
it into the list for good. These drive the real completion route on both store
backends with a scripted model.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from orchestrator.chat_organization import PROMOTE_AFTER_USER_TURNS
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.store import ChatStore

pytestmark = pytest.mark.usefixtures("isolated_store", "isolated_memory_store", "scripted_model")


@pytest.fixture
def scripted_model() -> Iterator[ScriptedModelClient]:
    """Answer every model call (the reply and the title call) with a short reply."""
    model = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text="Done."))
    app.dependency_overrides[get_model_client] = lambda: model
    yield model
    app.dependency_overrides.pop(get_model_client, None)


async def _turn(
    client: httpx.AsyncClient,
    *,
    origin: str | None = None,
    chat_id: str | None = None,
    project_id: str | None = None,
    store: bool | None = None,
    text: str = "turn the lights off",
) -> httpx.Response:
    """Send one buffered completion turn.

    Arguments:
        client: The ASGI-backed HTTP client.
        origin: The ``X-Sotto-Origin`` header value, or None to leave it out.
        chat_id: The chat to continue, or None to start one.
        project_id: The project to route to, or None for the default.
        store: The body's ``store`` field, or None to leave it out.
        text: The user message.

    Returns:
        The response.
    """
    headers: dict[str, str] = {}
    if origin is not None:
        headers["X-Sotto-Origin"] = origin
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    if project_id is not None:
        headers["X-Sotto-Project-Id"] = project_id
    body: dict[str, object] = {
        "model": "sotto",
        "messages": [{"role": "user", "content": text}],
    }
    if store is not None:
        body["store"] = store
    return await client.post("/v1/chat/completions", json=body, headers=headers)


async def test_wake_origin_creates_hidden_chat(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A wake turn that starts a chat leaves it hidden, with its first turn counted."""
    response = await _turn(client, origin="wake")

    assert response.status_code == 200
    chat = isolated_store.get_chat(response.headers["x-sotto-chat-id"])
    assert chat is not None
    assert chat.hidden is True
    assert chat.origin == "wake"
    assert chat.user_turns == 1


async def test_no_origin_creates_listed_chat(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A turn with no origin starts an ordinary listed chat from the app."""
    response = await _turn(client)

    assert response.status_code == 200
    chat = isolated_store.get_chat(response.headers["x-sotto-chat-id"])
    assert chat is not None
    assert chat.hidden is False
    assert chat.origin == "app"
    assert chat.user_turns == 1


@pytest.mark.parametrize("origin", ["app", "Wake", "phone"])
async def test_invalid_origin_400_no_side_effect(
    client: httpx.AsyncClient, isolated_store: ChatStore, origin: str
) -> None:
    """Only ``wake`` is a valid origin; anything else is refused before any write."""
    response = await _turn(client, origin=origin)

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_origin"
    assert error["param"] == "X-Sotto-Origin"
    assert isolated_store.list_chats().items == []
    # Not even the default project was minted for the refused turn.
    assert isolated_store.list_projects().items == []


async def test_blank_origin_is_absent(client: httpx.AsyncClient, isolated_store: ChatStore) -> None:
    """A blank header (a proxy injecting an empty one) is treated as no origin."""
    response = await _turn(client, origin="   ")

    assert response.status_code == 200
    chat = isolated_store.get_chat(response.headers["x-sotto-chat-id"])
    assert chat is not None
    assert chat.hidden is False
    assert chat.origin == "app"


async def test_typed_turn_on_hidden_chat_promotes_it(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """The owner coming back to a wake chat in the app moves it into the list at once."""
    first = await _turn(client, origin="wake")
    chat_id = first.headers["x-sotto-chat-id"]
    project_id = first.headers["x-sotto-project-id"]

    second = await _turn(client, chat_id=chat_id, project_id=project_id, text="and the fan")

    assert second.status_code == 200
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert chat.hidden is False
    assert chat.origin == "wake"
    assert chat.user_turns == 2


async def test_third_wake_turn_promotes(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A wake chat that becomes a real back-and-forth is promoted on its third turn."""
    assert PROMOTE_AFTER_USER_TURNS == 3
    first = await _turn(client, origin="wake")
    chat_id = first.headers["x-sotto-chat-id"]
    project_id = first.headers["x-sotto-project-id"]

    await _turn(client, origin="wake", chat_id=chat_id, project_id=project_id)
    after_two = isolated_store.get_chat(chat_id)
    assert after_two is not None
    assert after_two.hidden is True
    assert after_two.user_turns == 2

    await _turn(client, origin="wake", chat_id=chat_id, project_id=project_id)
    after_three = isolated_store.get_chat(chat_id)
    assert after_three is not None
    assert after_three.hidden is False
    assert after_three.user_turns == 3


async def test_last_activity_moves_chat_to_front(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A turn on an older chat moves it ahead of a newer one in the chat list."""
    older = (await _turn(client, text="first chat")).headers
    newer = (await _turn(client, text="second chat")).headers
    listed = [c.id for c in isolated_store.list_chats().items]
    assert listed == [newer["x-sotto-chat-id"], older["x-sotto-chat-id"]]

    await _turn(
        client,
        chat_id=older["x-sotto-chat-id"],
        project_id=older["x-sotto-project-id"],
        text="back to the first",
    )

    listed = [c.id for c in isolated_store.list_chats().items]
    assert listed == [older["x-sotto-chat-id"], newer["x-sotto-chat-id"]]
    via_rest = (await client.get("/v1/chats")).json()["items"]
    assert [c["id"] for c in via_rest] == listed


async def test_store_false_records_nothing(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A stateless turn neither counts, promotes, nor reorders, and creates no chat."""
    first = await _turn(client, origin="wake")
    chat_id = first.headers["x-sotto-chat-id"]
    before = isolated_store.get_chat(chat_id)
    assert before is not None

    named = await _turn(
        client, chat_id=chat_id, project_id=first.headers["x-sotto-project-id"], store=False
    )
    unnamed = await _turn(client, origin="wake", store=False)

    assert named.status_code == 200
    assert unnamed.status_code == 200
    after = isolated_store.get_chat(chat_id)
    assert after is not None
    assert after.hidden is True
    assert after.user_turns == before.user_turns
    assert after.last_activity_at == before.last_activity_at
    assert [c.id for c in isolated_store.list_chats().items] == [chat_id]


async def test_project_deleted_while_creating_chat_404s(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project deleted between its lookup and the chat's creation is a 404, not a 500."""
    project = isolated_store.create_project("Kitchen")
    create_chat = isolated_store.create_chat

    def delete_then_create(*args: object, **kwargs: object) -> object:
        isolated_store.delete_project(project.id)
        return create_chat(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(isolated_store, "create_chat", delete_then_create)

    response = await _turn(client, project_id=project.id)

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "project_not_found"
    assert error["param"] == "project_id"
    assert isolated_store.list_chats().items == []


async def test_wake_turn_on_listed_app_chat_keeps_it_listed(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A wake turn that names an existing app chat never hides it or changes its origin."""
    first = await _turn(client)
    chat_id = first.headers["x-sotto-chat-id"]

    second = await _turn(
        client, origin="wake", chat_id=chat_id, project_id=first.headers["x-sotto-project-id"]
    )

    assert second.status_code == 200
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert (chat.origin, chat.hidden, chat.user_turns) == ("app", False, 2)


async def test_padded_wake_origin_is_accepted(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """The value is matched after trimming surrounding whitespace (api.md 7.8)."""
    response = await _turn(client, origin=" wake ")

    assert response.status_code == 200
    chat = isolated_store.get_chat(response.headers["x-sotto-chat-id"])
    assert chat is not None
    assert (chat.origin, chat.hidden) == ("wake", True)


async def test_default_project_deleted_while_creating_chat_retries(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn that named no project never 404s on a default project deleted meanwhile.

    The client sent no project id, so a 404 would name an id it never saw. The turn
    resolves a fresh default project once and creates its chat there.
    """
    from orchestrator import main

    stale = main.default_project()
    create_chat = isolated_store.create_chat
    calls: list[str | None] = []

    def delete_first_then_create(*args: object, **kwargs: object) -> object:
        calls.append(args[0] if args else kwargs.get("project_id"))  # type: ignore[arg-type]
        if len(calls) == 1:
            isolated_store.delete_project(stale.id)
        return create_chat(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(isolated_store, "create_chat", delete_first_then_create)

    response = await _turn(client, origin="wake")

    assert response.status_code == 200
    fresh = response.headers["x-sotto-project-id"]
    assert fresh != stale.id
    assert calls == [stale.id, fresh]
    assert isolated_store.get_project(stale.id) is None
    chat = isolated_store.get_chat(response.headers["x-sotto-chat-id"])
    assert chat is not None
    assert (chat.project_id, chat.origin, chat.hidden) == (fresh, "wake", True)


# --- A chat moved under a stale binding (api.md 7.3 rule 4) -------------------


async def test_moved_chat_named_under_its_old_project_follows_the_chat(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A chat moved elsewhere keeps working: the turn runs in its new project and says so."""
    old = isolated_store.create_project("Old")
    new = isolated_store.create_project("New")
    chat = isolated_store.create_chat(old.id)
    isolated_store.update_chat(chat.id, project_id=new.id)

    response = await _turn(client, chat_id=chat.id, project_id=old.id, text="still here?")

    assert response.status_code == 200
    assert response.headers["x-sotto-project-id"] == new.id
    assert response.headers["x-sotto-chat-id"] == chat.id
    body = response.json()
    assert (body["project_id"], body["chat_id"]) == (new.id, chat.id)
    first_message = isolated_store.list_messages(chat.id).items[0]
    assert (first_message.role, first_message.content) == ("user", "still here?")
    assert [c.id for c in isolated_store.list_chats(old.id).items] == []


async def test_moved_chat_streamed_turn_echoes_the_new_project(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """The streamed turn echoes the chat's real project in its headers too."""
    old = isolated_store.create_project("Old")
    new = isolated_store.create_project("New")
    chat = isolated_store.create_chat(old.id)
    isolated_store.update_chat(chat.id, project_id=new.id)

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "stream": True,
            "messages": [{"role": "user", "content": "still here?"}],
        },
        headers={"X-Sotto-Project-Id": old.id, "X-Sotto-Chat-Id": chat.id},
    )

    assert response.status_code == 200
    assert response.headers["x-sotto-project-id"] == new.id
    assert response.headers["x-sotto-chat-id"] == chat.id


async def test_moved_chat_whose_old_project_is_gone_still_follows_the_chat(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """The chat wins even when the project the client still names was deleted."""
    old = isolated_store.create_project("Old")
    new = isolated_store.create_project("New")
    chat = isolated_store.create_chat(old.id)
    isolated_store.update_chat(chat.id, project_id=new.id)
    isolated_store.delete_project(old.id)

    response = await _turn(client, chat_id=chat.id, project_id=old.id)

    assert response.status_code == 200
    assert response.headers["x-sotto-project-id"] == new.id


async def test_unknown_chat_named_under_a_project_is_still_404(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """Following a moved chat never invents one: an unknown chat id is still a 404."""
    project = isolated_store.create_project("Home")

    response = await _turn(client, chat_id="chat_missing", project_id=project.id)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "chat_not_found"
    assert isolated_store.list_chats().items == []
