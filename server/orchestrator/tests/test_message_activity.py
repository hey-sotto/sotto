# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A turn's activity list is stored with the assistant message and served by REST."""

from __future__ import annotations

import httpx
import pytest

from orchestrator import activity
from orchestrator.store import ChatStore, Message

pytestmark = pytest.mark.usefixtures("isolated_store", "isolated_memory_store")

_NINE = {
    "id",
    "kind",
    "state",
    "label",
    "tool",
    "started_at",
    "ended_at",
    "summary",
    "detail",
}

_ITEMS: list[dict[str, object]] = [
    {
        "id": "tool_0_0",
        "kind": "tool",
        "state": "done",
        "label": "Set a timer",
        "tool": "set_timer",
        "started_at": 1.0,
        "ended_at": 2.0,
        "summary": "ok",
        "detail": None,
    },
    {
        "id": "think_0",
        "kind": "thinking",
        "state": "done",
        "label": "Thought",
        "tool": None,
        "started_at": None,
        "ended_at": None,
        "summary": None,
        "detail": "reasoning text",
    },
]


def _chat(store: ChatStore) -> str:
    return store.create_chat(store.create_project("P").id).id


def test_append_message_round_trips_activity_in_both_stores(isolated_store: ChatStore) -> None:
    chat_id = _chat(isolated_store)

    stored = isolated_store.append_message(
        chat_id, Message(role="assistant", content="Done.", activity=_ITEMS)
    )

    assert stored.activity == _ITEMS
    listed = isolated_store.list_messages(chat_id).items
    assert listed[0].activity == _ITEMS


def test_a_message_without_activity_reads_none(isolated_store: ChatStore) -> None:
    chat_id = _chat(isolated_store)
    isolated_store.append_message(chat_id, Message(role="assistant", content="Hi."))

    assert isolated_store.list_messages(chat_id).items[0].activity is None


def test_get_turn_reply_returns_activity(isolated_store: ChatStore) -> None:
    chat_id = _chat(isolated_store)
    isolated_store.append_turn_message(
        chat_id, Message(role="user", content="timer", turn_id="turn-1", created_at=1.0)
    )
    isolated_store.append_message(
        chat_id,
        Message(role="assistant", content="Done.", finish_reason="stop", activity=_ITEMS),
        created_at=2.0,
    )

    reply = isolated_store.get_turn_reply(chat_id, "turn-1")

    assert reply is not None
    assert reply.text == "Done."
    assert reply.activity == _ITEMS


def test_record_local_turn_stamps_served_on_phone_item(isolated_store: ChatStore) -> None:
    chat_id = _chat(isolated_store)

    isolated_store.record_local_turn(
        chat_id, "peer", "turn-1", "set a timer", "Timer set.", occurred_at=100.0
    )

    user, assistant = isolated_store.list_messages(chat_id).items
    assert user.activity is None
    assert assistant.activity is not None
    assert len(assistant.activity) == 1
    item = assistant.activity[0]
    assert set(item) == _NINE
    assert item["id"] == "served"
    assert item["kind"] == "served"
    assert item["state"] == "done"
    assert item["label"] == activity.LOCAL_SERVED_LABEL == "Answered on the phone"


async def test_list_messages_rest_returns_activity_on_assistant_messages(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat_id = _chat(isolated_store)
    isolated_store.append_message(chat_id, Message(role="user", content="timer"), created_at=1.0)
    isolated_store.append_message(
        chat_id, Message(role="assistant", content="Done.", activity=_ITEMS), created_at=2.0
    )

    body = (await client.get(f"/v1/chats/{chat_id}/messages")).json()

    items = body["items"][1]["activity"]
    assert items == _ITEMS
    assert all(set(item) == _NINE for item in items)


async def test_older_message_has_null_activity(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat_id = _chat(isolated_store)
    isolated_store.append_message(chat_id, Message(role="assistant", content="old"))

    body = (await client.get(f"/v1/chats/{chat_id}/messages")).json()

    assert "activity" in body["items"][0]
    assert body["items"][0]["activity"] is None


async def test_user_message_has_no_activity(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat_id = _chat(isolated_store)
    isolated_store.append_message(chat_id, Message(role="user", content="hi"))

    body = (await client.get(f"/v1/chats/{chat_id}/messages")).json()

    assert body["items"][0]["activity"] is None
