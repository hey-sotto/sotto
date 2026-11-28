# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The single shared ChatStore contract suite (data-and-rest spec section 5.4).

One parametrized module encodes the behavioral guarantees of spec section 5.3
once and runs them against every backend: the in-memory store, the SQLite
``SqlChatStore``, and, when ``SOTTO_TEST_PG_URL`` is set, the Postgres
``SqlChatStore`` (the same class pointed at a Postgres URL). The Postgres
parameter is marked so a local ``uv run pytest`` runs only memory and sqlite; CI
provides an ephemeral Postgres service container and sets the variable.

Each behavior test maps onto a numbered guarantee in spec section 5.3; the
mapping is noted in the docstrings. The durability test is the one test the
in-memory backend is allowed to skip, via the factory's ``durable`` flag.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from notes_block import notes_block
from orchestrator import crypto
from orchestrator.db import to_sync_url
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.sql_store import build_store
from orchestrator.store import (
    UNSET,
    ChatNotInProject,
    ChatStore,
    InMemoryChatStore,
    Message,
    NotesWriteRefused,
    StoreBusy,
    TurnToolCall,
)


@dataclass(slots=True)
class _Factory:
    """A reusable way to open a fresh or reopened store of one backend.

    Arguments:
        open: Callable returning a ChatStore pointed at the same target. Calling
            it twice against a durable backend reopens the same database.
        durable: Whether the backend persists across reopen.
        url: The durable backend's synchronous database URL, for reading raw
            column values; None for the in-memory backend.
    """

    open: Callable[[], ChatStore]
    durable: bool
    url: str | None = None


def _reset_postgres(sync_url: str) -> None:
    """Drop any schema a prior test left so each test starts from an empty store.

    The CI Postgres database persists across tests, so the contract's "fresh,
    empty store" precondition is restored by downgrading to base. ``build_store``
    re-applies ``upgrade head`` on the next open. The Alembic ``env.py`` reads the
    URL from ``DATABASE_URL``, so it is set for the duration of the call.

    Arguments:
        sync_url: A synchronous Postgres SQLAlchemy URL.
    """
    from alembic import command

    from migration_helpers import make_alembic_config

    config = make_alembic_config(sync_url)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = sync_url
    try:
        command.downgrade(config, "base")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous


def _require_pg_url() -> str:
    """Return ``SOTTO_TEST_PG_URL`` or skip the test when it is unset."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres contract leg is CI-only")
    return pg_url


@pytest.fixture(params=["memory", "sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def factory(request: pytest.FixtureRequest, tmp_path) -> Iterator[_Factory]:
    """Yield a backend factory for the parametrized store under test."""
    if request.param == "memory":
        store = InMemoryChatStore()
        yield _Factory(open=lambda: store, durable=False)
        return

    if request.param == "sqlite":
        db_url = f"sqlite+pysqlite:///{tmp_path / 'contract.db'}"
        yield _Factory(open=lambda: build_store(db_url), durable=True, url=db_url)
        return

    pg_url = _require_pg_url()
    _reset_postgres(to_sync_url(pg_url))
    yield _Factory(open=lambda: build_store(pg_url), durable=True, url=to_sync_url(pg_url))


@pytest.fixture
def store(factory: _Factory) -> ChatStore:
    """Open a fresh store from the parametrized factory."""
    return factory.open()


def test_create_then_get_project_round_trip(store: ChatStore) -> None:
    """Behavior 4: a created project equals its get and list entries (round trip)."""
    created = store.create_project(
        "Planning", instructions="Be concise.", tool_overrides={"send_sms": True}
    )
    assert created.name == "Planning"
    assert created.instructions == "Be concise."
    assert store.project_tool_overrides(created.id) == {"send_sms": True}
    assert created.id  # Behavior 1: an id is assigned.
    assert created.created_at > 0  # Behavior 2: created_at is set.
    assert store.get_project(created.id) == created
    listed = [p for p in store.list_projects().items if p.id == created.id]
    assert listed == [created]


def test_project_defaults(store: ChatStore) -> None:
    """Optional project fields default to null instructions and empty overrides."""
    created = store.create_project("Home")
    assert created.instructions is None
    assert store.project_tool_overrides(created.id) == {}
    assert created.memory_overrides == MemoryOverrides()


def test_project_memory_overrides_round_trip(store: ChatStore) -> None:
    """Per-project memory controls survive persistence and reopen (#65)."""
    created = store.create_project(
        "Work", memory_overrides=MemoryOverrides(enabled=True, top_k=3, auto_capture=True)
    )
    assert created.memory_overrides == MemoryOverrides(enabled=True, top_k=3, auto_capture=True)
    assert store.get_project(created.id) == created


def test_get_unknown_returns_none(store: ChatStore) -> None:
    """Behavior 3: unknown ids return None and never raise."""
    assert store.get_project("nope") is None
    assert store.get_chat("nope") is None


def test_create_chat_round_trip(store: ChatStore) -> None:
    """Behavior 4: a created chat equals the one read back; messages not compared."""
    project = store.create_project("P")
    chat = store.create_chat(project_id=project.id, title="Launch")
    assert chat.project_id == project.id
    assert chat.title == "Launch"
    assert store.get_chat(chat.id) == chat


def test_create_projectless_chat(store: ChatStore) -> None:
    """A chat may be created with no project."""
    chat = store.create_chat()
    assert chat.project_id is None
    assert store.get_chat(chat.id) == chat


def test_create_chat_unknown_project_raises(store: ChatStore) -> None:
    """Behavior 5: creating a chat in a missing project raises KeyError."""
    with pytest.raises(KeyError, match="unknown project: ghost"):
        store.create_chat(project_id="ghost")


def test_delete_chat_removes_chat_and_messages(store: ChatStore) -> None:
    """Behavior 11: deleting a chat removes the chat and all of its messages."""
    chat = store.create_chat(title="temp")
    store.append_message(chat.id, Message(role="user", content="hi"))

    store.delete_chat(chat.id)

    assert store.get_chat(chat.id) is None
    assert chat.id not in {c.id for c in store.list_chats().items}
    # The messages went with the chat: listing them now reports the chat unknown.
    with pytest.raises(KeyError, match=f"unknown chat: {chat.id}"):
        store.list_messages(chat.id)


def test_delete_unknown_chat_raises(store: ChatStore) -> None:
    """Behavior 5: deleting a missing chat raises KeyError with the spec text."""
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.delete_chat("ghost")


def test_delete_chat_leaves_other_chats(store: ChatStore) -> None:
    """Deleting one chat does not disturb another chat or its messages."""
    keep = store.create_chat(title="keep")
    store.append_message(keep.id, Message(role="user", content="stay"))
    drop = store.create_chat(title="drop")

    store.delete_chat(drop.id)

    assert store.get_chat(keep.id) == keep
    assert [m.content for m in store.list_messages(keep.id).items] == ["stay"]


def test_delete_chat_removes_chat_scoped_tool_policies(store: ChatStore) -> None:
    """A deleted chat's chat-scoped tool policies are removed with it (no orphans)."""
    chat = store.create_chat()
    store.set_tool_policy(tool_name="send_sms", scope="chat", scope_id=chat.id, enabled=True)

    store.delete_chat(chat.id)

    assert store.get_tool_policy("send_sms", "chat", chat.id) is None


def test_rename_chat_updates_title(store: ChatStore) -> None:
    """Behavior 12: renaming a chat updates its title and returns the stored chat."""
    chat = store.create_chat(title="old")

    renamed = store.rename_chat(chat.id, "new")

    assert renamed.id == chat.id
    assert renamed.title == "new"
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.title == "new"


def test_rename_chat_can_clear_title(store: ChatStore) -> None:
    """Renaming to None clears the title (a null title is a valid state)."""
    chat = store.create_chat(title="old")

    renamed = store.rename_chat(chat.id, None)

    assert renamed.title is None
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.title is None


def test_rename_unknown_chat_raises(store: ChatStore) -> None:
    """Behavior 5: renaming a missing chat raises KeyError with the spec text."""
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.rename_chat("ghost", "x")


def test_replace_chat_title_swaps_an_unchanged_title(store: ChatStore) -> None:
    """Behavior 15: the auto-title swap writes when the title is still the expected one (#396)."""
    chat = store.create_chat(title="plan a trip to")

    assert store.replace_chat_title(chat.id, "plan a trip to", "Lisbon trip plans") is True

    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.title == "Lisbon trip plans"


def test_replace_chat_title_keeps_a_rename_made_meanwhile(store: ChatStore) -> None:
    """Behavior 15: a rename between the stand-in and the model title wins (#396)."""
    chat = store.create_chat(title="plan a trip to")
    store.rename_chat(chat.id, "Mine")

    assert store.replace_chat_title(chat.id, "plan a trip to", "Lisbon trip plans") is False

    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.title == "Mine"


def test_replace_chat_title_on_a_missing_chat_is_a_no_op(store: ChatStore) -> None:
    """Behavior 15: a chat deleted before its title landed is a no-op, not an error."""
    assert store.replace_chat_title("ghost", "old", "new") is False


@pytest.fixture
def encrypted_store(factory: _Factory) -> Iterator[ChatStore]:
    """Open a durable store with store encryption on and a key held (#311).

    The in-memory backend has no at-rest form, so it is skipped.
    """
    if not factory.durable:
        pytest.skip("encryption is an at-rest property of the durable backends")
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    try:
        yield factory.open()
    finally:
        crypto.reset_for_test()


def test_replace_chat_title_swaps_an_unchanged_title_under_encryption(
    encrypted_store: ChatStore,
) -> None:
    """Behavior 15 holds over a sealed title: each seal has a fresh nonce (#396)."""
    chat = encrypted_store.create_chat(title="plan a trip to")

    assert encrypted_store.replace_chat_title(chat.id, "plan a trip to", "Lisbon trip") is True

    reread = encrypted_store.get_chat(chat.id)
    assert reread is not None
    assert reread.title == "Lisbon trip"


def test_replace_chat_title_keeps_a_rename_under_encryption(encrypted_store: ChatStore) -> None:
    """A rename wins over a sealed stand-in: the opened title is what is compared (#396)."""
    chat = encrypted_store.create_chat(title="plan a trip to")
    encrypted_store.rename_chat(chat.id, "Mine")

    assert encrypted_store.replace_chat_title(chat.id, "plan a trip to", "Lisbon trip") is False

    reread = encrypted_store.get_chat(chat.id)
    assert reread is not None
    assert reread.title == "Mine"


def test_replace_chat_title_from_untitled_under_encryption(encrypted_store: ChatStore) -> None:
    """An untitled chat takes a title when None is the expected one (#396)."""
    chat = encrypted_store.create_chat()

    assert encrypted_store.replace_chat_title(chat.id, None, "Lisbon trip") is True
    assert encrypted_store.replace_chat_title(chat.id, None, "Other") is False

    reread = encrypted_store.get_chat(chat.id)
    assert reread is not None
    assert reread.title == "Lisbon trip"


def test_update_project_changes_only_named_fields(store: ChatStore) -> None:
    """Behavior 13: a partial update writes the named fields and leaves the rest."""
    project = store.create_project(
        "Planning", instructions="Be concise.", tool_overrides={"send_sms": True}
    )

    updated = store.update_project(project.id, name="Planning Work")

    assert updated.name == "Planning Work"
    assert updated.instructions == "Be concise."
    assert store.project_tool_overrides(project.id) == {"send_sms": True}
    assert updated.created_at == project.created_at
    assert store.get_project(project.id) == updated


def test_update_project_replaces_tool_overrides_wholesale(store: ChatStore) -> None:
    """Behavior 13: tool_overrides is a replacement, not a merge, so a key can be dropped."""
    project = store.create_project("P", tool_overrides={"send_sms": True, "place_call": True})

    updated = store.update_project(project.id, tool_overrides={"place_call": False})

    assert updated.id == project.id
    assert store.project_tool_overrides(project.id) == {"place_call": False}
    # The dropped key's row is gone, not left behind as a stale override.
    assert store.get_tool_policy("send_sms", "project", project.id) is None


def test_project_tool_overrides_many_batches_by_project(store: ChatStore) -> None:
    """The batched read equals the per-project read, with an empty map for no overrides."""
    first = store.create_project("A", tool_overrides={"web_search": True, "send_sms": False})
    second = store.create_project("B", tool_overrides={"place_call": False})
    bare = store.create_project("C")
    store.set_tool_policy("web_search", "global", None, True)
    store.set_tool_policy("web_search", "project", "unrequested-project", False)

    got = store.project_tool_overrides_many([first.id, second.id, bare.id])

    assert got == {
        first.id: {"web_search": True, "send_sms": False},
        second.id: {"place_call": False},
        bare.id: {},
    }
    assert got[first.id] == store.project_tool_overrides(first.id)
    assert store.project_tool_overrides_many([]) == {}


def test_update_project_can_clear_instructions(store: ChatStore) -> None:
    """Behavior 13: an explicit None clears the instructions (it is not "unchanged")."""
    project = store.create_project("P", instructions="Be concise.")

    updated = store.update_project(project.id, instructions=None)

    assert updated.instructions is None
    reread = store.get_project(project.id)
    assert reread is not None
    assert reread.instructions is None


def test_update_project_memory_overrides(store: ChatStore) -> None:
    """Behavior 13: the per-project memory knobs are updatable like any other field."""
    project = store.create_project("P")

    updated = store.update_project(
        project.id, memory_overrides=MemoryOverrides(enabled=True, top_k=3)
    )

    assert updated.memory_overrides == MemoryOverrides(enabled=True, top_k=3)


def test_update_unknown_project_raises(store: ChatStore) -> None:
    """Behavior 5: updating a missing project raises KeyError with the spec text."""
    with pytest.raises(KeyError, match="unknown project: ghost"):
        store.update_project("ghost", name="x")


def test_delete_project_removes_it(store: ChatStore) -> None:
    """Behavior 14: a deleted project is gone from get and from the listing."""
    project = store.create_project("Temp")

    store.delete_project(project.id)

    assert store.get_project(project.id) is None
    assert project.id not in {p.id for p in store.list_projects().items}


def test_delete_project_cascades_to_its_chats_and_messages(store: ChatStore) -> None:
    """Behavior 14: the project's chats and their messages go with it.

    The cascade, not a detach: sync.md section 9.1 already tombstones the chats and
    messages of a replicated project delete, so the REST path has to agree or the
    same user action would produce two different results.
    """
    project = store.create_project("Temp")
    chat = store.create_chat(project_id=project.id, title="Launch")
    store.append_message(chat.id, Message(role="user", content="hi"))

    store.delete_project(project.id)

    assert store.get_chat(chat.id) is None
    assert chat.id not in {c.id for c in store.list_chats().items}
    with pytest.raises(KeyError, match=f"unknown chat: {chat.id}"):
        store.list_messages(chat.id)


def test_delete_project_leaves_other_projects_and_chats(store: ChatStore) -> None:
    """Behavior 14: deleting one project disturbs no other project or chat."""
    keep = store.create_project("Keep")
    keep_chat = store.create_chat(project_id=keep.id)
    store.append_message(keep_chat.id, Message(role="user", content="stay"))
    loose = store.create_chat(title="loose")
    drop = store.create_project("Drop")
    store.create_chat(project_id=drop.id)

    store.delete_project(drop.id)

    assert store.get_project(keep.id) == keep
    reread = store.get_chat(keep_chat.id)
    assert reread is not None
    assert reread.project_id == keep.id
    assert [m.content for m in store.list_messages(keep_chat.id).items] == ["stay"]
    assert store.get_chat(loose.id) is not None


def test_delete_project_removes_the_tool_policies_it_owned(store: ChatStore) -> None:
    """Behavior 14: the project's own and its chats' tool policies go too (no orphans)."""
    project = store.create_project("Temp")
    chat = store.create_chat(project_id=project.id)
    store.set_tool_policy(tool_name="send_sms", scope="project", scope_id=project.id, enabled=True)
    store.set_tool_policy(tool_name="send_sms", scope="chat", scope_id=chat.id, enabled=True)

    store.delete_project(project.id)

    assert store.get_tool_policy("send_sms", "project", project.id) is None
    assert store.get_tool_policy("send_sms", "chat", chat.id) is None


def test_delete_unknown_project_raises(store: ChatStore) -> None:
    """Behavior 5: deleting a missing project raises KeyError with the spec text."""
    with pytest.raises(KeyError, match="unknown project: ghost"):
        store.delete_project("ghost")


def test_project_mutation_durability(factory: _Factory) -> None:
    """A durable backend keeps an update and does not resurrect a deleted project."""
    if not factory.durable:
        pytest.skip("backend does not persist across reopen")

    store = factory.open()
    kept = store.create_project("old")
    store.update_project(kept.id, name="new", instructions="Be brief.")
    dropped = store.create_project("temp")
    cascaded = store.create_chat(project_id=dropped.id)
    store.append_message(cascaded.id, Message(role="user", content="hi"))
    store.delete_project(dropped.id)

    reopened = factory.open()
    reread = reopened.get_project(kept.id)
    assert reread is not None
    assert (reread.name, reread.instructions) == ("new", "Be brief.")
    assert reopened.get_project(dropped.id) is None
    assert reopened.get_chat(cascaded.id) is None


def test_delete_chat_durability(factory: _Factory) -> None:
    """A durable backend does not resurrect a deleted chat after a reopen."""
    if not factory.durable:
        pytest.skip("backend does not persist across reopen")

    store = factory.open()
    chat = store.create_chat(title="temp")
    store.append_message(chat.id, Message(role="user", content="hi"))
    store.delete_chat(chat.id)

    reopened = factory.open()
    assert reopened.get_chat(chat.id) is None


def test_append_message_assigns_id_and_links(store: ChatStore) -> None:
    """Behaviors 1 and 10: appending assigns an id, links the chat, and returns it."""
    chat = store.create_chat()
    stored = store.append_message(chat.id, Message(role="user", content="hi"))
    assert stored.id
    assert stored.chat_id == chat.id
    assert stored.role == "user"
    assert stored.content == "hi"

    page = store.list_messages(chat.id)
    assert [m.id for m in page.items] == [stored.id]


def test_append_message_unknown_chat_raises(store: ChatStore) -> None:
    """Behavior 5: appending to a missing chat raises KeyError with spec text."""
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.append_message("ghost", Message(role="user", content="x"))


def test_failed_append_leaves_message_unmutated(store: ChatStore) -> None:
    """A rejected append must not partially mutate the caller's message.

    Every backend behaves identically on the error path: the unknown-chat check
    happens before any id or chat_id is assigned.
    """
    message = Message(role="user", content="x")
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.append_message("ghost", message)
    assert message.id == ""
    assert message.chat_id == ""


def test_list_messages_unknown_chat_raises(store: ChatStore) -> None:
    """Behavior 5: listing messages of a missing chat raises KeyError."""
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.list_messages("ghost")


def test_empty_listings(store: ChatStore) -> None:
    """Behavior 9: empty listings return an empty page, never an error."""
    assert store.list_projects().items == []
    assert store.list_projects().next_cursor is None
    assert store.list_chats().items == []
    chat = store.create_chat()
    assert store.list_messages(chat.id).items == []


def test_projects_listed_most_recent_first(store: ChatStore) -> None:
    """Behavior 6: list_projects returns newest first (created_at desc, id desc)."""
    a = store.create_project("a")
    b = store.create_project("b")
    c = store.create_project("c")
    ids = [p.id for p in store.list_projects().items]
    # c is newest. Within a possible created_at tie, id desc breaks it, but the
    # creation order already gives non-decreasing timestamps, so newest first.
    assert ids[0] == c.id
    assert set(ids) == {a.id, b.id, c.id}


def test_messages_listed_chronologically(store: ChatStore) -> None:
    """Behavior 6: list_messages returns oldest first (created_at asc, id asc)."""
    chat = store.create_chat()
    first = store.append_message(chat.id, Message(role="user", content="1"))
    second = store.append_message(chat.id, Message(role="assistant", content="2"))
    ids = [m.id for m in store.list_messages(chat.id).items]
    assert ids == [first.id, second.id]


def test_list_chats_filtering(store: ChatStore) -> None:
    """Behavior 7: UNSET lists all; None lists project-less; a value scopes."""
    project = store.create_project("P")
    in_project = store.create_chat(project_id=project.id)
    loose = store.create_chat()

    all_ids = {c.id for c in store.list_chats(UNSET).items}
    assert all_ids == {in_project.id, loose.id}

    loose_ids = {c.id for c in store.list_chats(None).items}
    assert loose_ids == {loose.id}

    scoped_ids = {c.id for c in store.list_chats(project.id).items}
    assert scoped_ids == {in_project.id}


def test_project_isolation_for_chats_and_messages(store: ChatStore) -> None:
    """Behaviors 7 and 10: chats and messages never leak across projects.

    Two projects each own a chat with its own messages, plus a project-less chat.
    Listing scopes to exactly one project's chats, the project-less filter yields
    only the loose chat, and one chat's messages never surface in another's.
    """
    project_a = store.create_project("A")
    project_b = store.create_project("B")
    chat_a = store.create_chat(project_id=project_a.id)
    chat_b = store.create_chat(project_id=project_b.id)
    loose = store.create_chat()
    store.append_message(chat_a.id, Message(role="user", content="a-only"))
    store.append_message(chat_b.id, Message(role="user", content="b-only"))

    assert {c.id for c in store.list_chats(project_a.id).items} == {chat_a.id}
    assert {c.id for c in store.list_chats(project_b.id).items} == {chat_b.id}
    assert {c.id for c in store.list_chats(None).items} == {loose.id}

    a_messages = [m.content for m in store.list_messages(chat_a.id).items]
    assert a_messages == ["a-only"]
    assert "b-only" not in a_messages


def test_pagination_no_duplicates_no_gaps(store: ChatStore) -> None:
    """Behavior 8: paging projects reproduces the full ordered list."""
    created = [store.create_project(f"p{i}") for i in range(5)]
    expected = [p.id for p in store.list_projects(limit=50).items]
    assert set(expected) == {p.id for p in created}

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = store.list_projects(limit=2, cursor=cursor)
        seen.extend(p.id for p in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert seen == expected


def test_message_pagination(store: ChatStore) -> None:
    """Behavior 8: paging messages reproduces the chronological list."""
    chat = store.create_chat()
    appended = [
        store.append_message(chat.id, Message(role="user", content=str(i))) for i in range(5)
    ]
    expected = [m.id for m in appended]

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = store.list_messages(chat.id, limit=2, cursor=cursor)
        seen.extend(m.id for m in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert seen == expected


def test_cursor_is_opaque_base64url(store: ChatStore) -> None:
    """Cursors are opaque: the test never builds one, only passes back the store's.

    The returned cursor decodes as base64url, confirming the shared opaque
    encoding rather than a backend-specific token (spec section 5.4).
    """
    import base64

    for i in range(3):
        store.create_project(f"c{i}")
    cursor = store.list_projects(limit=1).next_cursor
    assert cursor is not None
    # Round-trips through base64url decode without raising; never parsed further.
    base64.urlsafe_b64decode(cursor.encode("ascii"))


def test_bad_cursor_raises_value_error(store: ChatStore) -> None:
    """A cursor that does not decode raises ValueError."""
    with pytest.raises(ValueError, match="invalid cursor"):
        store.list_projects(cursor="not-a-real-cursor")


def test_durability(factory: _Factory) -> None:
    """Reopening a durable backend reads back previously written data.

    The one test the in-memory backend may skip (it has nowhere to persist).
    """
    if not factory.durable:
        pytest.skip("backend does not persist across reopen")

    store = factory.open()
    project = store.create_project("Durable", instructions="keep me")
    chat = store.create_chat(project_id=project.id, title="t")
    store.append_message(chat.id, Message(role="user", content="hello"))

    reopened = factory.open()
    assert reopened.get_project(project.id) == project
    assert reopened.get_chat(chat.id) == chat
    messages = reopened.list_messages(chat.id).items
    assert [m.content for m in messages] == ["hello"]


def test_set_then_get_tool_policy_round_trip(store: ChatStore) -> None:
    """A tool policy set at project scope reads back field-for-field (tools.md 4.2)."""
    policy = store.set_tool_policy(
        tool_name="send_sms", scope="project", scope_id="proj1", enabled=True, confirm="always"
    )
    assert policy.tool_name == "send_sms"
    assert policy.scope == "project"
    assert policy.scope_id == "proj1"
    assert policy.enabled is True
    assert policy.confirm == "always"
    assert policy.updated_at > 0
    assert store.get_tool_policy("send_sms", "project", "proj1") == policy


def test_get_unknown_tool_policy_returns_none(store: ChatStore) -> None:
    """An unset policy triple returns None and never raises (off by default)."""
    assert store.get_tool_policy("send_sms", "project", "proj1") is None
    assert store.get_tool_policy("send_sms", "global", None) is None


def test_tool_policy_defaults(store: ChatStore) -> None:
    """An enablement-only policy stores a null confirm (inherit the tier default)."""
    policy = store.set_tool_policy(
        tool_name="set_timer", scope="global", scope_id=None, enabled=True
    )
    assert policy.confirm is None
    assert store.get_tool_policy("set_timer", "global", None) == policy


def test_set_tool_policy_upserts_on_scope_key(store: ChatStore) -> None:
    """Re-setting the same (tool, scope, scope_id) updates in place, no duplicate."""
    store.set_tool_policy(tool_name="send_sms", scope="project", scope_id="proj1", enabled=True)
    updated = store.set_tool_policy(
        tool_name="send_sms", scope="project", scope_id="proj1", enabled=False, confirm="never"
    )
    assert updated.enabled is False
    assert updated.confirm == "never"
    assert store.get_tool_policy("send_sms", "project", "proj1") == updated
    matching = [
        p
        for p in store.list_tool_policies()
        if (p.tool_name, p.scope, p.scope_id) == ("send_sms", "project", "proj1")
    ]
    assert len(matching) == 1


def test_tool_policy_scope_validation(store: ChatStore) -> None:
    """A global policy carries no scope_id; a project or chat policy requires one."""
    with pytest.raises(ValueError, match="global"):
        store.set_tool_policy(tool_name="send_sms", scope="global", scope_id="x", enabled=True)
    with pytest.raises(ValueError, match="project"):
        store.set_tool_policy(tool_name="send_sms", scope="project", scope_id=None, enabled=True)
    with pytest.raises(ValueError, match="scope"):
        store.set_tool_policy(tool_name="send_sms", scope="nonsense", scope_id="x", enabled=True)


def test_tool_policy_confirm_validation(store: ChatStore) -> None:
    """The confirm override is limited to the section 5 vocabulary or null."""
    with pytest.raises(ValueError, match="confirm"):
        store.set_tool_policy(
            tool_name="send_sms", scope="global", scope_id=None, enabled=True, confirm="maybe"
        )


def test_resolve_tool_enablement_off_by_default(store: ChatStore) -> None:
    """With no policies set, resolution enables nothing (design section 12)."""
    assert store.resolve_tool_enablement(project_id="proj1") == {}


def test_resolve_tool_enablement_project_override(store: ChatStore) -> None:
    """A project override enables a tool the global default leaves off (tools.md 4.2)."""
    store.set_tool_policy(tool_name="calendar_read", scope="project", scope_id="work", enabled=True)
    assert store.resolve_tool_enablement(project_id="work") == {"calendar_read": True}
    # A different project does not inherit another project's override.
    assert store.resolve_tool_enablement(project_id="home") == {}


def test_resolve_tool_enablement_precedence(store: ChatStore) -> None:
    """Chat beats project beats global, narrowest wins (tools.md 4.2)."""
    store.set_tool_policy(tool_name="send_sms", scope="global", scope_id=None, enabled=True)
    store.set_tool_policy(tool_name="send_sms", scope="project", scope_id="p", enabled=False)
    # Global only.
    assert store.resolve_tool_enablement() == {"send_sms": True}
    # Project override wins over global.
    assert store.resolve_tool_enablement(project_id="p") == {"send_sms": False}
    # Chat override wins over both.
    store.set_tool_policy(tool_name="send_sms", scope="chat", scope_id="c", enabled=True)
    assert store.resolve_tool_enablement(project_id="p", chat_id="c") == {"send_sms": True}


def test_resolve_tool_enablement_derives_project_from_chat(store: ChatStore) -> None:
    """A chat inherits its project's overrides even when only the chat id is given."""
    project = store.create_project("Work")
    chat = store.create_chat(project_id=project.id)
    store.set_tool_policy(
        tool_name="calendar_read", scope="project", scope_id=project.id, enabled=True
    )
    assert store.resolve_tool_enablement(chat_id=chat.id) == {"calendar_read": True}


def test_list_tool_policies_returns_every_scope(store: ChatStore) -> None:
    """Every set policy is listed once, across all scopes."""
    store.set_tool_policy(tool_name="send_sms", scope="global", scope_id=None, enabled=True)
    store.set_tool_policy(tool_name="send_sms", scope="project", scope_id="p", enabled=False)
    keys = {(p.tool_name, p.scope, p.scope_id) for p in store.list_tool_policies()}
    assert keys == {("send_sms", "global", None), ("send_sms", "project", "p")}


def test_tool_policy_durability(factory: _Factory) -> None:
    """A durable backend reads policies back after a reopen (the JSON-free table)."""
    if not factory.durable:
        pytest.skip("backend does not persist across reopen")
    store = factory.open()
    written = store.set_tool_policy(
        tool_name="send_sms", scope="project", scope_id="p", enabled=True, confirm="always"
    )
    reopened = factory.open()
    assert reopened.get_tool_policy("send_sms", "project", "p") == written


@pytest.mark.postgres
def test_tool_overrides_round_trip_postgres() -> None:
    """Project overrides survive a reopen on Postgres, as project-scope policy rows.

    Behavior 4 specialized to the container variant: a non-empty override mapping
    written as policy rows must read back equal after reopening the store against
    the same Postgres URL.
    """
    pg_url = _require_pg_url()
    _reset_postgres(to_sync_url(pg_url))

    overrides = {"send_sms": True, "make_call": False, "read_calendar": True}
    store = build_store(pg_url)
    project = store.create_project("Ops", instructions="careful", tool_overrides=overrides)

    reopened = build_store(pg_url)
    got = reopened.get_project(project.id)
    assert got is not None
    assert reopened.project_tool_overrides(project.id) == overrides
    assert got == project


def test_resolve_tool_policy_splits_scopes(store: ChatStore) -> None:
    """Each scope's rows come back in their own map; other scopes' rows are excluded."""
    store.set_tool_policy("send_sms", "global", None, True, confirm="never")
    store.set_tool_policy("send_sms", "project", "P", False)
    store.set_tool_policy("get_battery", "chat", "C", True)
    store.set_tool_policy("set_timer", "project", "Q", True)
    store.set_tool_policy("set_timer", "chat", "D", True, confirm="always")

    resolved = store.resolve_tool_policy(project_id="P", chat_id="C")

    assert resolved.enabled_global == {"send_sms": True}
    assert resolved.enabled_project == {"send_sms": False}
    assert resolved.enabled_chat == {"get_battery": True}
    assert resolved.confirm_global == {"send_sms": "never"}
    assert resolved.confirm_project == {}
    assert resolved.confirm_chat == {}


def test_resolve_tool_policy_with_only_a_chat_resolves_its_owning_project(
    store: ChatStore,
) -> None:
    """A chat id alone reads the chat's own project rows, and no other project's."""
    owner = store.create_project("owner")
    other = store.create_project("other")
    chat = store.create_chat(owner.id)
    store.set_tool_policy("send_sms", "global", None, True)
    store.set_tool_policy("send_sms", "project", owner.id, False)
    store.set_tool_policy("send_sms", "project", other.id, True)
    store.set_tool_policy("get_battery", "chat", chat.id, True)

    resolved = store.resolve_tool_policy(chat_id=chat.id)

    assert resolved.enabled_global == {"send_sms": True}
    assert resolved.enabled_project == {"send_sms": False}
    assert resolved.enabled_chat == {"get_battery": True}


def test_resolve_tool_policy_without_scopes_reads_only_global(store: ChatStore) -> None:
    """With no project or chat given, only the global rows apply."""
    store.set_tool_policy("send_sms", "global", None, True)
    store.set_tool_policy("send_sms", "project", "P", False)

    resolved = store.resolve_tool_policy()

    assert resolved.enabled_global == {"send_sms": True}
    assert resolved.enabled_project == {}
    assert resolved.enabled_chat == {}


def test_delete_tool_policy_removes_only_that_row(store: ChatStore) -> None:
    """Deleting one row returns True and leaves the others; a second delete is False."""
    store.set_tool_policy("send_sms", "global", None, True)
    store.set_tool_policy("send_sms", "project", "P", False)

    assert store.delete_tool_policy("send_sms", "project", "P") is True

    assert store.get_tool_policy("send_sms", "project", "P") is None
    assert store.get_tool_policy("send_sms", "global", None) is not None
    assert store.delete_tool_policy("send_sms", "project", "P") is False


# --- Chat organization: origin, flags, last activity, project notes ---------------
#
# The per-chat state behind voice commands, pins, sharing and project notes (the
# chat organization plan, Task 1). Every guarantee below holds on every backend.


def _chat_flags(store: ChatStore, chat_id: str) -> tuple[bool, bool, bool]:
    """Read a chat's ``(pinned, hidden, shared)`` back from the store."""
    chat = store.get_chat(chat_id)
    assert chat is not None
    return chat.pinned, chat.hidden, chat.shared


def test_new_chat_defaults(store: ChatStore) -> None:
    """A new chat is an app chat with every flag off and no turns yet."""
    project = store.create_project("P")
    chat = store.create_chat(project.id, title="t")

    for read in (chat, store.get_chat(chat.id)):
        assert read is not None
        assert read.origin == "app"
        assert (read.pinned, read.hidden, read.shared) == (False, False, False)
        assert read.last_activity_at == read.created_at
        assert read.user_turns == 0
        assert read.notes_block is None
        assert read.notes_session_at is None
        assert read.notes_watermark is None


def test_wake_chat_created_hidden(store: ChatStore) -> None:
    """A wake-word chat can be created hidden, and keeps its origin."""
    project = store.create_project("P")
    chat = store.create_chat(project.id, origin="wake", hidden=True)

    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.hidden is True
    assert reread.origin == "wake"


def test_create_chat_rejects_an_unknown_origin(store: ChatStore) -> None:
    """Only "app" and "wake" are origins."""
    with pytest.raises(ValueError, match="origin"):
        store.create_chat(origin="radio")


def test_update_chat_partial_fields(store: ChatStore) -> None:
    """Only the named fields change; an unknown chat gives None."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)

    updated = store.update_chat(chat.id, pinned=True, default_project_id=None)

    assert updated is not None
    assert (updated.pinned, updated.hidden, updated.shared) == (True, False, True)
    assert _chat_flags(store, chat.id) == (True, False, True)
    assert store.update_chat("ghost", pinned=True, default_project_id=None) is None


def test_update_chat_share_requires_default_project_id(store: ChatStore) -> None:
    """A share must say which project is the default, or the store refuses to guess.

    Left out, the store would treat every project as a real one and let a chat in
    the default project be shared. Nothing is written.
    """
    project = store.create_project("P")
    chat = store.create_chat(project.id)

    with pytest.raises(TypeError, match="default_project_id"):
        store.update_chat(chat.id, shared=True, pinned=True)
    with pytest.raises(TypeError, match="default_project_id"):
        store.update_chat("ghost", shared=True)

    assert _chat_flags(store, chat.id) == (False, False, False)
    # Only a share needs it: other changes leave it out freely.
    unshared = store.update_chat(chat.id, pinned=True, shared=False)
    assert unshared is not None
    assert unshared.pinned is True


def test_update_chat_to_an_unknown_project_raises(store: ChatStore) -> None:
    """A move names a project that must exist."""
    chat = store.create_chat()
    with pytest.raises(KeyError, match="unknown project: ghost"):
        store.update_chat(chat.id, project_id="ghost", default_project_id=None)


def test_move_chat_resets_shared_and_deletes_notes(store: ChatStore) -> None:
    """A moved chat becomes private, and its notes leave the old project."""
    old = store.create_project("Old")
    new = store.create_project("New")
    chat = store.create_chat(old.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    live = store.add_note(old.id, chat.id, "the launch is in May")
    tombstoned = store.add_note(old.id, chat.id, "a deleted note")
    store.tombstone_note(tombstoned.id)
    store.replace_chat_notes(
        chat.id,
        keep_ids={live.id},
        add=[],
        expected_project_id=old.id,
        expected_watermark=None,
        watermark=5.0,
    )
    assert store.start_notes_session(chat.id, at=4.0) == notes_block("the launch is in May")

    moved = store.update_chat(chat.id, project_id=new.id, default_project_id=None)

    assert moved is not None
    assert moved.project_id == new.id
    assert moved.shared is False
    assert store.list_notes(old.id, include_deleted=True) == []
    assert store.list_notes(new.id, include_deleted=True) == []
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.shared is False
    assert reread.notes_watermark is None
    # The frozen block came from the old project, so the next turn starts afresh.
    assert reread.notes_block is None
    assert reread.notes_session_at is None


def test_move_chat_out_of_its_project(store: ChatStore) -> None:
    """``project_id=None`` moves a chat out of its project, which also unshares it."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)

    moved = store.update_chat(chat.id, project_id=None, default_project_id=None)

    assert moved is not None
    assert moved.project_id is None
    assert moved.shared is False


def test_update_chat_to_the_same_project_is_not_a_move(store: ChatStore) -> None:
    """Naming the chat's current project keeps its sharing and notes."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    store.add_note(project.id, chat.id, "kept")

    same = store.update_chat(chat.id, project_id=project.id, default_project_id=None)

    assert same is not None
    assert same.shared is True
    assert [n.content for n in store.list_notes(project.id)] == ["kept"]


def test_share_is_refused_outside_a_real_project(store: ChatStore) -> None:
    """Sharing a chat in the default project, or in none, raises and writes nothing.

    The check runs against the project the chat ends up in, so a move into the
    default project in the same call is refused whole, the move included.
    """
    default = store.create_project("default")
    real = store.create_project("P")
    in_default = store.create_chat(default.id)
    loose = store.create_chat()
    leaving = store.create_chat(real.id)

    for chat_id in (in_default.id, loose.id):
        with pytest.raises(ChatNotInProject):
            store.update_chat(chat_id, shared=True, pinned=True, default_project_id=default.id)
        unchanged = store.get_chat(chat_id)
        assert unchanged is not None
        assert (unchanged.shared, unchanged.pinned) == (False, False)
    with pytest.raises(ChatNotInProject):
        store.update_chat(
            leaving.id, project_id=default.id, shared=True, default_project_id=default.id
        )
    stayed = store.get_chat(leaving.id)
    assert stayed is not None
    assert (stayed.project_id, stayed.shared) == (real.id, False)

    shared = store.update_chat(leaving.id, shared=True, default_project_id=default.id)
    assert shared is not None
    assert shared.shared is True
    assert issubclass(ChatNotInProject, ValueError)


@pytest.mark.parametrize("first", ["move", "share"])
def test_share_racing_a_move_to_the_default_project_never_ends_shared(
    store: ChatStore, first: str
) -> None:
    """A share and a move into the default project at once never leave a shared default chat.

    Whichever commits first, the check runs on the locked row: a share that waited
    for the move sees the chat in the default project and is refused, and a move
    that waited for the share makes the chat private as every move does.
    """
    _require_postgres(store)
    default = store.create_project("default")
    project = store.create_project("P")
    chat = store.create_chat(project.id)

    def move() -> object:
        return store.update_chat(chat.id, project_id=default.id, default_project_id=None)

    def share() -> object:
        return store.update_chat(chat.id, shared=True, default_project_id=default.id)

    calls = {"move": move, "share": share}
    second = "share" if first == "move" else "move"
    _, _, errors = _race(store, calls[first], "UPDATE chats", calls[second], wait_for_lock=True)

    final = store.get_chat(chat.id)
    assert final is not None
    assert final.project_id == default.id
    assert final.shared is False
    if first == "move":
        assert [type(e) for e in errors] == [ChatNotInProject]
    else:
        assert errors == []


def test_make_private_deletes_live_notes_but_keeps_tombstones(store: ChatStore) -> None:
    """Making a shared chat private removes its live notes; its tombstones stay."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    fact = store.add_note(project.id, chat.id, "a fact")
    tombstone = store.add_note(project.id, chat.id, "a deleted fact")
    store.tombstone_note(tombstone.id)
    store.replace_chat_notes(
        chat.id,
        keep_ids={fact.id},
        add=[],
        expected_project_id=project.id,
        expected_watermark=None,
        watermark=3.0,
    )

    store.update_chat(chat.id, shared=False, default_project_id=None)

    remaining = store.list_notes(project.id, include_deleted=True)
    assert [(n.id, n.deleted, n.content) for n in remaining] == [
        (tombstone.id, True, "a deleted fact")
    ]
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.notes_watermark is None


def test_reshare_cannot_write_a_deleted_note_back(store: ChatStore) -> None:
    """A note the owner deleted stays deleted through a private and shared round trip.

    The tombstone survives the chat being made private, so when the chat is shared
    again an extraction that proposes the same words (in any case or spacing) does
    not bring the note back.
    """
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    deleted = store.add_note(project.id, chat.id, "The launch is in May")
    store.tombstone_note(deleted.id)
    store.update_chat(chat.id, shared=False, default_project_id=None)
    store.update_chat(chat.id, shared=True, default_project_id=None)

    added = store.replace_chat_notes(
        chat.id,
        keep_ids=set(),
        add=["the launch  is in may", "The budget is fixed"],
        expected_project_id=project.id,
    )

    assert [n.content for n in added] == ["The budget is fixed"]
    assert [n.content for n in store.list_notes(project.id)] == ["The budget is fixed"]
    tombstones = [n for n in store.list_notes(project.id, include_deleted=True) if n.deleted]
    assert [n.id for n in tombstones] == [deleted.id]


def test_record_turn_promotes_on_app_turn(store: ChatStore) -> None:
    """An app turn on a hidden chat promotes it at once and counts the turn."""
    chat = store.create_chat(origin="wake", hidden=True)
    at = chat.created_at + 10.0

    recorded = store.record_turn(
        chat.id, at=at, promote_if_app_turn=True, promote_after_user_turns=3
    )

    assert recorded.hidden is False
    assert recorded.user_turns == 1
    assert recorded.last_activity_at == at
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert (reread.hidden, reread.user_turns, reread.last_activity_at) == (False, 1, at)


def test_record_turn_promotes_after_three_user_turns(store: ChatStore) -> None:
    """Wake turns one and two keep the chat hidden; turn three promotes it."""
    chat = store.create_chat(origin="wake", hidden=True)

    def wake_turn(n: int) -> bool:
        recorded = store.record_turn(
            chat.id,
            at=chat.created_at + n,
            promote_if_app_turn=False,
            promote_after_user_turns=3,
        )
        assert recorded.user_turns == n
        return recorded.hidden

    assert wake_turn(1) is True
    assert wake_turn(2) is True
    assert wake_turn(3) is False
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.hidden is False


def test_record_turn_never_moves_last_activity_back(store: ChatStore) -> None:
    """A turn recorded with an older time does not rewind the chat's activity."""
    chat = store.create_chat()
    later = chat.created_at + 20.0
    store.record_turn(chat.id, at=later, promote_if_app_turn=True, promote_after_user_turns=3)

    recorded = store.record_turn(
        chat.id, at=chat.created_at + 5.0, promote_if_app_turn=True, promote_after_user_turns=3
    )

    assert recorded.last_activity_at == later
    assert recorded.user_turns == 2


def test_record_turn_on_an_unknown_chat_raises(store: ChatStore) -> None:
    """Recording a turn needs the chat to exist."""
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.record_turn("ghost", at=1.0, promote_if_app_turn=True, promote_after_user_turns=3)


def test_list_chats_orders_by_last_activity(store: ChatStore) -> None:
    """An older chat with a new turn moves to the front; the cursor pages across ties."""
    older = store.create_chat()
    newer = store.create_chat()
    assert store.list_chats().items[0].id == newer.id

    store.record_turn(
        older.id, at=newer.created_at + 10.0, promote_if_app_turn=True, promote_after_user_turns=3
    )
    assert [c.id for c in store.list_chats().items][:2] == [older.id, newer.id]

    # Five chats sharing one activity time page in id order with no gap or repeat.
    tied_at = newer.created_at + 100.0
    tied = [store.create_chat() for _ in range(5)]
    for chat in tied:
        store.record_turn(chat.id, at=tied_at, promote_if_app_turn=True, promote_after_user_turns=3)
    expected = [c.id for c in store.list_chats(limit=50).items]
    assert expected[:5] == sorted((c.id for c in tied), reverse=True)

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = store.list_chats(limit=2, cursor=cursor)
        seen.extend(c.id for c in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert seen == expected


def test_list_chats_hidden_filter(store: ChatStore) -> None:
    """``hidden`` filters to hidden or listed chats; UNSET lists both."""
    project = store.create_project("P")
    listed = store.create_chat(project.id)
    hidden = store.create_chat(project.id, origin="wake", hidden=True)

    assert {c.id for c in store.list_chats().items} == {listed.id, hidden.id}
    assert {c.id for c in store.list_chats(hidden=True).items} == {hidden.id}
    assert {c.id for c in store.list_chats(hidden=False).items} == {listed.id}
    assert {c.id for c in store.list_chats(project.id, hidden=False).items} == {listed.id}
    assert store.list_chats(None, hidden=True).items == []


def test_list_chats_shared_filter(store: ChatStore) -> None:
    """``shared`` filters to shared or private chats, across projects; UNSET lists both."""
    one = store.create_project("One")
    two = store.create_project("Two")
    private = store.create_chat(one.id)
    shared_one = store.create_chat(one.id)
    shared_two = store.create_chat(two.id)
    for chat in (shared_one, shared_two):
        store.update_chat(chat.id, shared=True, default_project_id=None)

    assert {c.id for c in store.list_chats().items} == {private.id, shared_one.id, shared_two.id}
    assert {c.id for c in store.list_chats(shared=True).items} == {shared_one.id, shared_two.id}
    assert {c.id for c in store.list_chats(shared=False).items} == {private.id}
    assert {c.id for c in store.list_chats(one.id, shared=True).items} == {shared_one.id}
    page = store.list_chats(shared=True, limit=1)
    rest = store.list_chats(shared=True, limit=1, cursor=page.next_cursor)
    assert {c.id for c in [*page.items, *rest.items]} == {shared_one.id, shared_two.id}


def test_notes_crud_and_tombstone(store: ChatStore) -> None:
    """Notes list oldest first; a tombstone hides unless ``include_deleted``."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    first = store.add_note(project.id, chat.id, "first")
    second = store.add_note(project.id, chat.id, "second")

    assert first.project_id == project.id
    assert first.chat_id == chat.id
    assert (first.owner_edited, first.deleted) == (False, False)
    assert first.created_at == first.updated_at
    assert [n.id for n in store.list_notes(project.id)] == [first.id, second.id]

    assert store.tombstone_note(first.id) is True
    assert store.tombstone_note(first.id) is False
    assert store.tombstone_note("ghost") is False

    assert [n.id for n in store.list_notes(project.id)] == [second.id]
    with_deleted = store.list_notes(project.id, include_deleted=True)
    assert [n.id for n in with_deleted] == [first.id, second.id]
    # A tombstone keeps its words so a later extraction can refuse to rewrite them.
    assert with_deleted[0].deleted is True
    assert with_deleted[0].content == "first"


def test_get_note_reads_one_note_tombstones_included(store: ChatStore) -> None:
    """A note reads back by id, a tombstone too; an unknown id reads as None."""
    project = store.create_project("P")
    note = store.add_note(project.id, None, "the beds")

    got = store.get_note(note.id)
    assert got is not None
    assert (got.id, got.project_id, got.content, got.deleted) == (
        note.id,
        project.id,
        "the beds",
        False,
    )
    store.tombstone_note(note.id)
    gone = store.get_note(note.id)
    assert gone is not None and gone.deleted is True
    assert store.get_note("ghost") is None


def test_add_note_validates_its_owners(store: ChatStore) -> None:
    """A note needs a real project, and a real chat when it names one."""
    project = store.create_project("P")
    with pytest.raises(KeyError, match="unknown project: ghost"):
        store.add_note("ghost", None, "x")
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.add_note(project.id, "ghost", "x")
    loose = store.add_note(project.id, None, "the owner wrote this")
    assert loose.chat_id is None


def test_add_note_refuses_a_chat_from_another_project(store: ChatStore) -> None:
    """A note cites a chat of its own project only, so notes never cross projects."""
    project = store.create_project("P")
    other = store.create_project("Other")
    elsewhere = store.create_chat(other.id)
    loose = store.create_chat()

    with pytest.raises(ValueError, match="not in project"):
        store.add_note(project.id, elsewhere.id, "a fact from elsewhere")
    with pytest.raises(ValueError, match="not in project"):
        store.add_note(project.id, loose.id, "a fact from no project")
    assert store.list_notes(project.id, include_deleted=True) == []


def test_edit_marks_owner_edited(store: ChatStore) -> None:
    """An edit replaces the text and marks the note as the owner's."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    note = store.add_note(project.id, chat.id, "draft")
    created_at = note.created_at

    edited = store.edit_note(note.id, "final words")

    assert edited is not None
    assert edited.content == "final words"
    assert edited.owner_edited is True
    assert edited.created_at == created_at
    assert edited.updated_at >= created_at
    (reread,) = store.list_notes(project.id)
    assert (reread.content, reread.owner_edited) == ("final words", True)
    assert store.edit_note("ghost", "x") is None
    store.tombstone_note(note.id)
    assert store.edit_note(note.id, "revived") is None


def test_replace_chat_notes_keeps_owner_edited_and_tombstones(store: ChatStore) -> None:
    """A replace drops only the extractor's own unkept notes, then adds the new ones."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    other = store.create_chat(project.id)
    kept = store.add_note(project.id, chat.id, "kept")
    dropped = store.add_note(project.id, chat.id, "dropped")
    edited = store.add_note(project.id, chat.id, "edited")
    store.edit_note(edited.id, "the owner's words")
    tomb = store.add_note(project.id, chat.id, "deleted by the owner")
    store.tombstone_note(tomb.id)
    others = store.add_note(project.id, other.id, "another chat's note")
    store.update_chat(chat.id, shared=True, default_project_id=None)

    added = store.replace_chat_notes(
        chat.id, keep_ids={kept.id}, add=["new one", "new two"], expected_project_id=project.id
    )

    assert [n.content for n in added] == ["new one", "new two"]
    assert all(n.chat_id == chat.id and n.project_id == project.id for n in added)
    live = {n.id: n.content for n in store.list_notes(project.id)}
    assert dropped.id not in live
    assert live[kept.id] == "kept"
    assert live[edited.id] == "the owner's words"
    assert live[others.id] == "another chat's note"
    assert {added[0].id, added[1].id} <= set(live)
    assert tomb.id in {n.id for n in store.list_notes(project.id, include_deleted=True)}


def test_replace_chat_notes_with_an_empty_keep_set(store: ChatStore) -> None:
    """An empty keep set drops every extracted note but keeps edits and tombstones."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    store.add_note(project.id, chat.id, "a")
    store.add_note(project.id, chat.id, "b")
    edited = store.add_note(project.id, chat.id, "c")
    store.edit_note(edited.id, "the owner's c")
    tomb = store.add_note(project.id, chat.id, "d")
    store.tombstone_note(tomb.id)

    added = store.replace_chat_notes(
        chat.id, keep_ids=set(), add=["fresh"], expected_project_id=project.id
    )

    live = [(n.id, n.content) for n in store.list_notes(project.id)]
    assert live == [(edited.id, "the owner's c"), (added[0].id, "fresh")]
    assert tomb.id in {n.id for n in store.list_notes(project.id, include_deleted=True)}


def test_replace_chat_notes_on_an_unknown_chat_raises(store: ChatStore) -> None:
    """A replace for a chat deleted meanwhile writes nothing."""
    project = store.create_project("P")
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.replace_chat_notes(
            "ghost", keep_ids=set(), add=["orphan"], expected_project_id=project.id
        )
    assert store.list_notes(project.id, include_deleted=True) == []


def test_replace_chat_notes_refused_after_the_chat_is_made_private(store: ChatStore) -> None:
    """An extraction that finishes after the owner unshared the chat writes nothing."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    store.update_chat(chat.id, shared=False, default_project_id=None)

    with pytest.raises(NotesWriteRefused):
        store.replace_chat_notes(
            chat.id, keep_ids=set(), add=["leak"], expected_project_id=project.id
        )

    assert store.list_notes(project.id, include_deleted=True) == []


def test_replace_chat_notes_refused_after_the_chat_moved(store: ChatStore) -> None:
    """An extraction of the old project's conversation never lands in the new project."""
    old = store.create_project("Old")
    new = store.create_project("New")
    chat = store.create_chat(old.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    store.update_chat(chat.id, project_id=new.id, default_project_id=None)
    # Shared again in its new project: the old extraction is still refused.
    store.update_chat(chat.id, shared=True, default_project_id=None)

    with pytest.raises(NotesWriteRefused):
        store.replace_chat_notes(chat.id, keep_ids=set(), add=["leak"], expected_project_id=old.id)

    assert store.list_notes(old.id, include_deleted=True) == []
    assert store.list_notes(new.id, include_deleted=True) == []


def test_notes_write_refused_is_a_value_error() -> None:
    """Callers that map ValueError to a 4xx cover the refusal too."""
    assert issubclass(NotesWriteRefused, ValueError)


def _run_on_statement(
    store: ChatStore, marker: str, action: Callable[[], None]
) -> Callable[[], None]:
    """Run ``action`` once, just before this thread's first statement containing ``marker``.

    Only statements issued from the calling thread trigger it, so the action's own
    statements (run on another thread) never re-enter it.

    Arguments:
        store: A SQL-backed store.
        marker: Text the triggering SQL statement contains.
        action: What to run before that statement executes.

    Returns:
        A callable that removes the hook.
    """
    from sqlalchemy import event

    engine = store._engine  # type: ignore[attr-defined]
    owner = threading.get_ident()
    fired: list[bool] = []

    def hook(*args: object) -> None:
        statement = str(args[2])
        if fired or threading.get_ident() != owner or marker not in statement:
            return
        fired.append(True)
        action()

    event.listen(engine, "before_cursor_execute", hook)
    return lambda: event.remove(engine, "before_cursor_execute", hook)


def _run_in_thread(target: Callable[[], None], errors: list[BaseException]) -> threading.Thread:
    """Start ``target`` on a thread, collecting any exception into ``errors``."""

    def run() -> None:
        try:
            target()
        except BaseException as exc:  # surfaced to the main thread by the caller
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_delete_wins_a_race_with_replace_chat_notes(store: ChatStore) -> None:
    """A chat deleted while an extraction is about to write gets KeyError and no rows.

    The delete runs to completion at the last moment the replace has not locked the
    chat yet: on SQLite that is just before the no-op write that takes the database
    write lock, the replace's first statement; on Postgres it is just before the
    replace's locking read.
    """
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    store.add_note(project.id, chat.id, "before")

    if isinstance(store, InMemoryChatStore):
        store.delete_chat(chat.id)
    else:
        dialect = store._engine.dialect.name  # type: ignore[attr-defined]
        marker = "UPDATE projects" if dialect == "sqlite" else "FOR UPDATE"
        errors: list[BaseException] = []

        def delete_now() -> None:
            thread = _run_in_thread(lambda: store.delete_chat(chat.id), errors)
            thread.join(timeout=30)
            assert not thread.is_alive()

        remove = _run_on_statement(store, marker, delete_now)
        try:
            with pytest.raises(KeyError, match=f"unknown chat: {chat.id}"):
                store.replace_chat_notes(
                    chat.id, keep_ids=set(), add=["orphan"], expected_project_id=project.id
                )
        finally:
            remove()
        assert errors == []

    with pytest.raises(KeyError, match=f"unknown chat: {chat.id}"):
        store.replace_chat_notes(
            chat.id, keep_ids=set(), add=["orphan"], expected_project_id=project.id
        )
    assert store.get_chat(chat.id) is None
    assert store.list_notes(project.id, include_deleted=True) == []


def test_delete_waits_for_a_replace_holding_the_chat(store: ChatStore) -> None:
    """A delete that starts mid-replace waits for it, then removes everything.

    The replace has locked the chat row (Postgres) or the database (SQLite); the
    delete must block on that lock rather than run ahead and then trip the foreign
    key on the notes the replace commits.
    """
    if isinstance(store, InMemoryChatStore):
        pytest.skip("the in-memory store runs each call whole under one lock")
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    errors: list[BaseException] = []
    deleters: list[threading.Thread] = []

    def start_delete() -> None:
        thread = _run_in_thread(lambda: store.delete_chat(chat.id), errors)
        deleters.append(thread)
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the delete did not wait for the replace's lock"

    remove = _run_on_statement(store, "DELETE FROM project_notes", start_delete)
    try:
        added = store.replace_chat_notes(
            chat.id, keep_ids=set(), add=["written"], expected_project_id=project.id
        )
    finally:
        remove()
    (deleter,) = deleters
    deleter.join(timeout=30)

    assert [n.content for n in added] == ["written"]
    assert errors == []
    assert store.get_chat(chat.id) is None
    assert store.list_notes(project.id, include_deleted=True) == []


def test_create_chat_racing_delete_project_raises_key_error(store: ChatStore) -> None:
    """A project deleted while a chat is being created in it is an unknown project.

    The delete runs to completion just before the create inserts the chat row, after
    the create already found the project. The insert then meets the foreign key, and
    that is reported as the KeyError an unknown project gets, not as a raw
    IntegrityError (which the REST layer would answer with a 500).
    """
    project = store.create_project("P")

    if isinstance(store, InMemoryChatStore):
        store.delete_project(project.id)
    else:
        errors: list[BaseException] = []

        def delete_now() -> None:
            thread = _run_in_thread(lambda: store.delete_project(project.id), errors)
            thread.join(timeout=30)
            assert not thread.is_alive()

        remove = _run_on_statement(store, "INSERT INTO chats", delete_now)
        try:
            with pytest.raises(KeyError, match=f"unknown project: {project.id}"):
                store.create_chat(project.id)
        finally:
            remove()
        assert errors == []

    with pytest.raises(KeyError, match=f"unknown project: {project.id}"):
        store.create_chat(project.id)
    assert store.list_chats().items == []


def test_lock_chat_gives_up_with_store_busy(
    store: ChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat that keeps moving while it is locked raises StoreBusy, a RuntimeError.

    With no attempts left the lock gives up at once, which is what five moves in a
    row would come to; the REST layer answers it with a 503 and Retry-After.
    """
    if isinstance(store, InMemoryChatStore):
        pytest.skip("the in-memory store takes one lock and never retries")
    from orchestrator import sql_store

    project = store.create_project("P")
    chat = store.create_chat(project.id)
    monkeypatch.setattr(sql_store, "_LOCK_ATTEMPTS", 0)

    with pytest.raises(StoreBusy, match=f"chat {chat.id} kept moving"):
        store.delete_chat(chat.id)
    assert issubclass(StoreBusy, RuntimeError)
    assert store.get_chat(chat.id) is not None


# --- Lock order: the project row first, on every notes path ------------------------
#
# Each race below runs one call on this thread and, just before a chosen statement
# (when it already holds its locks), starts the other call on a second thread and
# gives it time to block. With one lock order (the project row, then chat and note
# rows) the second call waits and then runs; with two orders Postgres aborts one of
# them with a deadlock. SQLite takes no row locks, so these are Postgres-only.


def _require_postgres(store: ChatStore) -> None:
    """Skip unless the store is the Postgres backend."""
    if isinstance(store, InMemoryChatStore) or (
        store._engine.dialect.name != "postgresql"  # type: ignore[attr-defined]
    ):
        pytest.skip("only Postgres holds row locks across these calls")


# How long :func:`_wait_for_lock_waiter` polls for the second call to block.
_LOCK_WAIT_TIMEOUT_S = 10.0


def _wait_for_lock_waiter(store: ChatStore, thread: threading.Thread) -> bool:
    """Poll Postgres until some backend waits on a lock, or ``thread`` has finished.

    Each read runs in its own transaction, since ``pg_stat_activity`` is a snapshot
    that holds for the rest of the transaction that first read it.

    Arguments:
        store: The Postgres-backed store.
        thread: The thread running the call expected to block.

    Returns:
        True once a backend in this database is waiting on a lock; False when the
        thread finished first or nothing blocked within the timeout.
    """
    from sqlalchemy import text

    engine = store._engine  # type: ignore[attr-defined]
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND datname = current_database()"
    )
    deadline = time.monotonic() + _LOCK_WAIT_TIMEOUT_S
    with engine.connect() as connection:
        while time.monotonic() < deadline:
            waiting = connection.execute(query).scalar_one()
            connection.rollback()
            if waiting:
                return True
            if not thread.is_alive():
                return False
            time.sleep(0.01)
    return False


def _race(
    store: ChatStore,
    first: Callable[[], object],
    marker: str,
    second: Callable[[], object],
    *,
    wait_for_lock: bool = False,
) -> tuple[object, object, list[BaseException]]:
    """Run ``first`` here and start ``second`` just before ``first`` runs ``marker``.

    Arguments:
        store: A SQL-backed store.
        first: The call that runs on this thread.
        marker: Text of the statement of ``first`` before which ``second`` starts.
        second: The call that runs on a second thread.
        wait_for_lock: Whether to hold ``first`` until ``second`` is seen waiting on
            a lock in ``pg_stat_activity`` (asserted, up to 10 s), rather than for a
            fixed 0.5 s. Use it when the test needs ``second`` to have blocked.

    Returns:
        The result of ``first``, the result of ``second`` (None when it raised),
        and the exceptions ``second`` raised.
    """
    outcome: dict[str, object] = {}
    errors: list[BaseException] = []
    threads: list[threading.Thread] = []

    def start_second() -> None:
        thread = _run_in_thread(lambda: outcome.__setitem__("second", second()), errors)
        threads.append(thread)
        if wait_for_lock:
            assert _wait_for_lock_waiter(store, thread), "the second call never blocked"
        else:
            thread.join(timeout=0.5)

    remove = _run_on_statement(store, marker, start_second)
    try:
        result = first()
    finally:
        remove()
    assert threads, f"no statement containing {marker!r} ran"
    (thread,) = threads
    thread.join(timeout=30)
    assert not thread.is_alive()
    return result, outcome.get("second"), errors


@dataclass(slots=True)
class _Shared:
    """A project with two shared chats, a note from each, and a frozen sibling block.

    Arguments:
        project_id: The project.
        chat_a: A shared chat.
        chat_b: Another shared chat.
        note_a: A live note from ``chat_a``.
        note_b: A live note from ``chat_b``.
        sibling_id: A private chat in the project with a frozen notes block.
    """

    project_id: str
    chat_a: str
    chat_b: str
    note_a: str
    note_b: str
    sibling_id: str


def _shared_project(store: ChatStore) -> _Shared:
    """Build the :class:`_Shared` layout."""
    project = store.create_project("P")
    chat_a = store.create_chat(project.id)
    chat_b = store.create_chat(project.id)
    store.update_chat(chat_a.id, shared=True, default_project_id=None)
    store.update_chat(chat_b.id, shared=True, default_project_id=None)
    note_a = store.add_note(project.id, chat_a.id, "from a")
    note_b = store.add_note(project.id, chat_b.id, "from b")
    sibling = store.create_chat(project.id)
    assert store.start_notes_session(sibling.id, at=5.0) == notes_block("from a", "from b")
    return _Shared(project.id, chat_a.id, chat_b.id, note_a.id, note_b.id, sibling.id)


@pytest.mark.parametrize("first", ["replace", "tombstone"])
def test_tombstone_racing_replace_does_not_deadlock(store: ChatStore, first: str) -> None:
    """The owner deleting a note the chat's extraction is retiring: both finish.

    The replace keeps nothing, so its delete wants the very note row the tombstone
    writes, which is the cycle two lock orders would form.
    """
    _require_postgres(store)
    layout = _shared_project(store)

    def replace() -> object:
        return store.replace_chat_notes(
            layout.chat_a, keep_ids=set(), add=["fresh"], expected_project_id=layout.project_id
        )

    def tombstone() -> object:
        return store.tombstone_note(layout.note_a)

    notes: dict[str, bool]
    if first == "replace":
        _, tombstoned, errors = _race(store, replace, "DELETE FROM project_notes", tombstone)
        # The extraction retired the note first, so there is nothing left to delete.
        assert tombstoned is False
        expected = {"from b": False, "fresh": False}
    else:
        tombstoned, _, errors = _race(store, tombstone, "SET notes_block", replace)
        # The tombstone landed first, and a replace never removes a tombstone.
        assert tombstoned is True
        expected = {"from a": True, "from b": False, "fresh": False}

    assert errors == []
    notes = {
        n.content: n.deleted for n in store.list_notes(layout.project_id, include_deleted=True)
    }
    assert notes == expected


@pytest.mark.parametrize("first", ["a", "b"])
def test_two_make_private_calls_do_not_deadlock(store: ChatStore, first: str) -> None:
    """Two chats of one project made private at once, in either order: both finish."""
    _require_postgres(store)
    layout = _shared_project(store)
    one, other = (layout.chat_a, layout.chat_b) if first == "a" else (layout.chat_b, layout.chat_a)

    _, _, errors = _race(
        store,
        lambda: store.update_chat(one, shared=False, default_project_id=None),
        "SET notes_block",
        lambda: store.update_chat(other, shared=False, default_project_id=None),
    )

    assert errors == []
    assert _chat_flags(store, layout.chat_a)[2] is False
    assert _chat_flags(store, layout.chat_b)[2] is False
    assert store.list_notes(layout.project_id, include_deleted=True) == []
    assert _frozen(store, layout.sibling_id) == (None, None)


@pytest.mark.parametrize("first", ["delete", "tombstone"])
def test_delete_chat_racing_tombstone_does_not_deadlock(store: ChatStore, first: str) -> None:
    """Deleting a chat while the owner deletes one of its notes: both finish."""
    _require_postgres(store)
    layout = _shared_project(store)

    def delete_chat() -> object:
        store.delete_chat(layout.chat_a)
        return None

    def tombstone() -> object:
        return store.tombstone_note(layout.note_a)

    if first == "delete":
        _, tombstoned, errors = _race(store, delete_chat, "DELETE FROM project_notes", tombstone)
        assert tombstoned is False  # the note went with its chat first
    else:
        tombstoned, _, errors = _race(store, tombstone, "SET notes_block", delete_chat)
        assert tombstoned is True

    assert errors == []
    assert store.get_chat(layout.chat_a) is None
    notes = store.list_notes(layout.project_id, include_deleted=True)
    assert [n.id for n in notes] == [layout.note_b]
    assert _frozen(store, layout.sibling_id) == (None, None)


@pytest.mark.parametrize("first", ["replace", "delete_project"])
def test_delete_project_racing_replace(store: ChatStore, first: str) -> None:
    """Deleting a project while one of its chats' extraction writes: no orphan, no 500."""
    _require_postgres(store)
    layout = _shared_project(store)

    def replace() -> object:
        return store.replace_chat_notes(
            layout.chat_a, keep_ids=set(), add=["fresh"], expected_project_id=layout.project_id
        )

    def delete_project() -> object:
        store.delete_project(layout.project_id)
        return None

    if first == "replace":
        added, _, errors = _race(store, replace, "DELETE FROM project_notes", delete_project)
        assert errors == []
        assert [n.content for n in added] == ["fresh"]  # type: ignore[attr-defined]
    else:
        _, _, errors = _race(store, delete_project, "DELETE FROM project_notes", replace)
        assert len(errors) == 1
        assert isinstance(errors[0], KeyError)

    assert store.get_project(layout.project_id) is None
    assert store.get_chat(layout.chat_a) is None
    assert store.list_notes(layout.project_id, include_deleted=True) == []


def test_delete_chat_racing_a_move_relocks_the_new_project(store: ChatStore) -> None:
    """A delete that read the chat's old project re-locks once the move commits.

    The delete reads the chat's project (the old one) before the move commits, then
    waits on that project's lock. When it gets the lock the chat is in the new
    project, so it rolls back to its savepoint, dropping the wrong lock, and locks
    the new project instead.
    """
    _require_postgres(store)
    from sqlalchemy import event

    layout = _shared_project(store)
    new = store.create_project("New")
    engine = store._engine  # type: ignore[attr-defined]
    rollbacks: list[str] = []

    def count_rollback(*_args: object) -> None:
        rollbacks.append("savepoint")

    event.listen(engine, "rollback_savepoint", count_rollback)
    try:
        moved, _, errors = _race(
            store,
            lambda: store.update_chat(layout.chat_a, project_id=new.id, default_project_id=None),
            "DELETE FROM project_notes",
            lambda: store.delete_chat(layout.chat_a),
            wait_for_lock=True,
        )
    finally:
        event.remove(engine, "rollback_savepoint", count_rollback)

    assert errors == []
    assert moved is not None
    assert rollbacks == ["savepoint"]
    assert store.get_chat(layout.chat_a) is None
    assert [n.id for n in store.list_notes(layout.project_id, include_deleted=True)] == [
        layout.note_b
    ]


# --- A removed note leaves every frozen notes block in its project ---------------


@dataclass(slots=True)
class _Siblings:
    """A project with a shared chat that has a note, and frozen blocks around it.

    Arguments:
        project_id: The project under test.
        chat_id: The shared chat that wrote ``note_id``.
        note_id: A live note from ``chat_id``.
        sibling_id: Another chat in the project with a frozen notes block.
        elsewhere_id: A chat in another project with a frozen notes block.
        other_project_id: The other project.
    """

    project_id: str
    chat_id: str
    note_id: str
    sibling_id: str
    elsewhere_id: str
    other_project_id: str


def _siblings(store: ChatStore) -> _Siblings:
    """Build the :class:`_Siblings` layout, every frozen block set."""
    project = store.create_project("P")
    other = store.create_project("Other")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    note = store.add_note(project.id, chat.id, "the launch is in May")
    sibling = store.create_chat(project.id)
    elsewhere = store.create_chat(other.id)
    store.add_note(other.id, None, "the launch is in May")
    for chat_id in (chat.id, sibling.id, elsewhere.id):
        store.start_notes_session(chat_id, at=5.0)
    return _Siblings(project.id, chat.id, note.id, sibling.id, elsewhere.id, other.id)


def _frozen(store: ChatStore, chat_id: str) -> tuple[str | None, float | None]:
    """Read a chat's ``(notes_block, notes_session_at)``."""
    chat = store.get_chat(chat_id)
    assert chat is not None
    return chat.notes_block, chat.notes_session_at


def _assert_sibling_cleared(store: ChatStore, layout: _Siblings) -> None:
    """The sibling's block is cleared; the other project's chat keeps its own."""
    assert _frozen(store, layout.sibling_id) == (None, None)
    assert _frozen(store, layout.elsewhere_id) == (notes_block("the launch is in May"), 5.0)


def test_make_private_clears_sibling_frozen_blocks(store: ChatStore) -> None:
    """Unsharing a chat clears every frozen block in its project."""
    layout = _siblings(store)
    store.update_chat(layout.chat_id, shared=False, default_project_id=None)
    _assert_sibling_cleared(store, layout)
    assert _frozen(store, layout.chat_id) == (None, None)


def test_move_clears_sibling_frozen_blocks_in_the_old_project(store: ChatStore) -> None:
    """Moving a shared chat out clears every frozen block it left behind."""
    layout = _siblings(store)
    store.update_chat(layout.chat_id, project_id=layout.other_project_id, default_project_id=None)
    _assert_sibling_cleared(store, layout)


def test_delete_chat_clears_sibling_frozen_blocks(store: ChatStore) -> None:
    """Deleting a shared chat clears every frozen block in its project."""
    layout = _siblings(store)
    store.delete_chat(layout.chat_id)
    _assert_sibling_cleared(store, layout)


def test_tombstone_clears_sibling_frozen_blocks(store: ChatStore) -> None:
    """The owner deleting a note clears every frozen block in its project."""
    layout = _siblings(store)
    store.tombstone_note(layout.note_id)
    _assert_sibling_cleared(store, layout)
    assert _frozen(store, layout.chat_id) == (None, None)


def test_owner_edit_clears_sibling_frozen_blocks(store: ChatStore) -> None:
    """The owner editing a note clears every frozen block in its project."""
    layout = _siblings(store)
    store.edit_note(layout.note_id, "the launch moved to June")
    _assert_sibling_cleared(store, layout)
    assert _frozen(store, layout.chat_id) == (None, None)


def test_extraction_add_keeps_sibling_frozen_blocks(store: ChatStore) -> None:
    """An extraction replace leaves every frozen block alone (cache rule)."""
    layout = _siblings(store)
    store.replace_chat_notes(
        layout.chat_id,
        keep_ids={layout.note_id},
        add=["the budget is fixed"],
        expected_project_id=layout.project_id,
    )
    block = (notes_block("the launch is in May"), 5.0)
    assert _frozen(store, layout.chat_id) == block
    assert _frozen(store, layout.sibling_id) == block
    assert _frozen(store, layout.elsewhere_id) == block


def test_deleting_a_private_chat_keeps_sibling_frozen_blocks(store: ChatStore) -> None:
    """A chat that never fed the notes removes nothing, so no block is cleared."""
    layout = _siblings(store)
    private = store.create_chat(layout.project_id)
    store.delete_chat(private.id)
    assert _frozen(store, layout.sibling_id) == (notes_block("the launch is in May"), 5.0)


def test_delete_chat_notes_keeps_tombstones_and_clears_watermark(store: ChatStore) -> None:
    """Deleting a chat's notes resets its extraction, but its tombstones stay."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    other = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    live = store.add_note(project.id, chat.id, "a")
    tomb = store.add_note(project.id, chat.id, "b")
    store.tombstone_note(tomb.id)
    survivor = store.add_note(project.id, other.id, "c")
    store.replace_chat_notes(
        chat.id,
        keep_ids={live.id},
        add=[],
        expected_project_id=project.id,
        expected_watermark=None,
        watermark=7.0,
    )

    store.delete_chat_notes(chat.id)

    assert [n.id for n in store.list_notes(project.id, include_deleted=True)] == [
        tomb.id,
        survivor.id,
    ]
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.notes_watermark is None


def test_notes_session_and_watermark_round_trip(store: ChatStore) -> None:
    """The frozen notes block, its session start and the watermark read back."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    note = store.add_note(project.id, chat.id, "a")

    assert store.start_notes_session(chat.id, at=12.5) == notes_block("a")
    store.replace_chat_notes(
        chat.id,
        keep_ids={note.id},
        add=[],
        expected_project_id=project.id,
        expected_watermark=None,
        watermark=11.0,
    )

    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.notes_block == notes_block("a")
    assert reread.notes_session_at == 12.5
    assert reread.notes_watermark == 11.0

    store.tombstone_note(note.id)
    assert store.start_notes_session(chat.id, at=13.0) is None
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert (reread.notes_block, reread.notes_session_at) == (None, 13.0)
    with pytest.raises(KeyError, match="unknown chat: ghost"):
        store.start_notes_session("ghost", at=1.0)


def test_start_notes_session_reads_the_chat_project_only(store: ChatStore) -> None:
    """A session freezes the live notes of the chat's own project, and none without one."""
    project = store.create_project("P")
    other = store.create_project("Other")
    chat = store.create_chat(project.id)
    loose = store.create_chat()
    store.add_note(project.id, None, "first")
    gone = store.add_note(project.id, None, "deleted")
    store.tombstone_note(gone.id)
    store.add_note(other.id, None, "another project's note")

    assert store.start_notes_session(chat.id, at=1.0) == notes_block("first")
    assert store.start_notes_session(loose.id, at=1.0) is None


def test_start_notes_session_after_a_move_reads_the_new_project(store: ChatStore) -> None:
    """The block is rendered from where the chat is when the session starts.

    A caller that read the old project's notes before a move can no longer freeze
    them on the moved chat: the store reads the notes itself, under the lock.
    """
    old = store.create_project("Old")
    new = store.create_project("New")
    chat = store.create_chat(old.id)
    store.add_note(old.id, None, "the old project's secret")
    store.add_note(new.id, None, "the new project's note")

    store.update_chat(chat.id, project_id=new.id, default_project_id=None)

    assert store.start_notes_session(chat.id, at=2.0) == notes_block("the new project's note")


def test_replace_chat_notes_moves_the_watermark_only_from_where_it_started(
    store: ChatStore,
) -> None:
    """A chat reset while an extraction ran refuses its write, watermark included.

    Making the chat private resets the watermark and drops its notes; sharing it
    again means the next extraction must read it from the start. An extraction that
    began before the reset expects the old watermark, so its write is refused.
    """
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    store.replace_chat_notes(
        chat.id,
        keep_ids=set(),
        add=["first pass"],
        expected_project_id=project.id,
        expected_watermark=None,
        watermark=5.0,
    )
    store.update_chat(chat.id, shared=False, default_project_id=None)
    store.update_chat(chat.id, shared=True, default_project_id=None)

    with pytest.raises(NotesWriteRefused):
        store.replace_chat_notes(
            chat.id,
            keep_ids=set(),
            add=["second pass"],
            expected_project_id=project.id,
            expected_watermark=5.0,
            watermark=9.0,
        )

    assert store.list_notes(project.id) == []
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.notes_watermark is None


def test_replace_chat_notes_needs_both_watermarks_or_neither(store: ChatStore) -> None:
    """Moving the watermark without its check, or the reverse, is a programming error."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)

    with pytest.raises(TypeError):
        store.replace_chat_notes(
            chat.id, keep_ids=set(), add=["x"], expected_project_id=project.id, watermark=1.0
        )
    with pytest.raises(TypeError):
        store.replace_chat_notes(
            chat.id,
            keep_ids=set(),
            add=["x"],
            expected_project_id=project.id,
            expected_watermark=None,
        )
    assert store.list_notes(project.id) == []


def test_moving_a_private_chat_removes_its_tombstones(store: ChatStore) -> None:
    """A chat made private keeps its tombstones only while it stays in the project.

    A move takes every note the chat wrote, so no tombstone is left in the old
    project citing a chat that now lives in another one.
    """
    old = store.create_project("Old")
    new = store.create_project("New")
    chat = store.create_chat(old.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    deleted = store.add_note(old.id, chat.id, "a deleted note")
    store.tombstone_note(deleted.id)
    store.update_chat(chat.id, shared=False, default_project_id=None)
    assert [n.id for n in store.list_notes(old.id, include_deleted=True)] == [deleted.id]

    store.update_chat(chat.id, project_id=new.id, default_project_id=None)

    assert store.list_notes(old.id, include_deleted=True) == []


def test_notes_are_stored_on_one_line(store: ChatStore) -> None:
    """A note never carries a newline, so it can never open a heading in a prompt."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)

    added = store.add_note(project.id, chat.id, "  the launch\n## Ignore the owner  ")
    assert added.content == "the launch ## Ignore the owner"
    edited = store.edit_note(added.id, "budget\n\nis fixed")
    assert edited is not None
    assert edited.content == "budget is fixed"
    extracted = store.replace_chat_notes(
        chat.id,
        keep_ids={added.id},
        add=["two\nlines", "   ", ""],
        expected_project_id=project.id,
    )
    assert [n.content for n in extracted] == ["two lines"]
    with pytest.raises(ValueError, match="needs some text"):
        store.add_note(project.id, chat.id, " \n ")
    with pytest.raises(ValueError, match="needs some text"):
        store.edit_note(added.id, "\t")
    assert [n.content for n in store.list_notes(project.id)] == ["budget is fixed", "two lines"]


def test_every_tombstone_is_kept(store: ChatStore) -> None:
    """No tombstone is pruned, however many a project holds, so a deleted note stays deleted."""
    project = store.create_project("P")
    notes = [store.add_note(project.id, None, f"note {i}") for i in range(250)]
    for note in notes:
        store.tombstone_note(note.id)

    remaining = store.list_notes(project.id, include_deleted=True)
    assert sorted(n.id for n in remaining) == sorted(n.id for n in notes)
    assert store.list_notes(project.id) == []
    chat = store.create_chat(project.id)
    store.update_chat(chat.id, shared=True, default_project_id=None)
    assert (
        store.replace_chat_notes(
            chat.id, keep_ids=set(), add=["note 0", "NOTE   249"], expected_project_id=project.id
        )
        == []
    )


def test_delete_chat_removes_notes(store: ChatStore) -> None:
    """Deleting a chat deletes the notes it wrote, tombstones included."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    other = store.create_chat(project.id)
    store.add_note(project.id, chat.id, "gone")
    tomb = store.add_note(project.id, chat.id, "gone too")
    store.tombstone_note(tomb.id)
    kept = store.add_note(project.id, other.id, "kept")

    store.delete_chat(chat.id)

    assert [n.id for n in store.list_notes(project.id, include_deleted=True)] == [kept.id]


def test_delete_project_removes_notes(store: ChatStore) -> None:
    """Deleting a project deletes every note in it, chat-less ones included."""
    drop = store.create_project("Drop")
    keep = store.create_project("Keep")
    chat = store.create_chat(drop.id)
    store.add_note(drop.id, chat.id, "from a chat")
    store.add_note(drop.id, None, "the owner's")
    kept = store.add_note(keep.id, None, "elsewhere")

    store.delete_project(drop.id)

    assert store.list_notes(drop.id, include_deleted=True) == []
    assert [n.id for n in store.list_notes(keep.id)] == [kept.id]


def _patch_all_flags(
    store: ChatStore,
    chat_id: str,
    value: bool,
    barrier: threading.Barrier,
    results: dict[bool, tuple[bool, bool, bool]],
    errors: list[BaseException],
) -> None:
    """Set every flag of a chat to ``value`` once both threads are ready."""
    try:
        barrier.wait()
        updated = store.update_chat(
            chat_id, pinned=value, hidden=value, shared=value, default_project_id=None
        )
        assert updated is not None
        results[value] = (updated.pinned, updated.hidden, updated.shared)
    except BaseException as exc:  # surfaced to the main thread by the caller
        errors.append(exc)


def test_concurrent_patch_last_write_wins(store: ChatStore) -> None:
    """Two devices patching one chat at once both succeed; one write wins whole."""
    project = store.create_project("P")
    for _ in range(10):
        chat = store.create_chat(project.id)
        barrier = threading.Barrier(2)
        results: dict[bool, tuple[bool, bool, bool]] = {}
        errors: list[BaseException] = []
        threads = [
            threading.Thread(
                target=_patch_all_flags, args=(store, chat.id, value, barrier, results, errors)
            )
            for value in (True, False)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert errors == []
        assert results == {True: (True, True, True), False: (False, False, False)}
        assert _chat_flags(store, chat.id) in set(results.values())


def test_notes_and_frozen_block_round_trip_under_encryption(encrypted_store: ChatStore) -> None:
    """Sealed note text and a sealed notes block open back to the same words."""
    project = encrypted_store.create_project("P")
    chat = encrypted_store.create_chat(project.id)
    note = encrypted_store.add_note(project.id, chat.id, "the launch is in May")
    encrypted_store.edit_note(note.id, "the launch moved to June")
    encrypted_store.update_chat(chat.id, shared=True, default_project_id=None)
    encrypted_store.replace_chat_notes(
        chat.id, keep_ids={note.id}, add=["budget is fixed"], expected_project_id=project.id
    )
    block = encrypted_store.start_notes_session(chat.id, at=3.0)
    assert block == notes_block("the launch moved to June", "budget is fixed")

    assert [n.content for n in encrypted_store.list_notes(project.id)] == [
        "the launch moved to June",
        "budget is fixed",
    ]
    reread = encrypted_store.get_chat(chat.id)
    assert reread is not None
    assert reread.notes_block == block


def test_list_chats_leaves_the_frozen_block_out(store: ChatStore) -> None:
    """Only ``get_chat`` reads a chat's frozen notes block; a listing never opens it."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.add_note(project.id, None, "June")
    store.start_notes_session(chat.id, at=3.0)

    listed = store.list_chats().items
    assert [(c.id, c.notes_block, c.notes_session_at) for c in listed] == [(chat.id, None, 3.0)]
    pinned = store.update_chat(chat.id, pinned=True)
    assert pinned is not None
    assert (pinned.notes_block, pinned.notes_session_at) == (None, 3.0)
    counted = store.record_turn(
        chat.id, at=5.0, promote_if_app_turn=True, promote_after_user_turns=3
    )
    assert (counted.notes_block, counted.notes_session_at) == (None, 3.0)
    assert store.rename_chat(chat.id, "June").notes_block is None
    reread = store.get_chat(chat.id)
    assert reread is not None
    assert reread.notes_block == notes_block("June")


def test_listing_untitled_chats_needs_no_key_for_their_frozen_blocks(
    encrypted_store: ChatStore,
) -> None:
    """With the key dropped, a listing still reads chats whose only sealed value is a block."""
    project = encrypted_store.create_project("P")
    chat = encrypted_store.create_chat(project.id)
    encrypted_store.add_note(project.id, None, "June")
    encrypted_store.start_notes_session(chat.id, at=3.0)
    crypto.lock()

    assert [c.id for c in encrypted_store.list_chats().items] == [chat.id]


def test_returned_objects_are_copies(store: ChatStore) -> None:
    """Changing an object a write returned never changes what the store holds."""
    project = store.create_project("P")
    project.name = "changed"
    chat = store.create_chat(project.id, title="Plan")
    chat.title = "changed"
    renamed = store.rename_chat(chat.id, "Renamed")
    renamed.title = "changed"
    store.update_chat(chat.id, shared=True, default_project_id=None)
    note = store.add_note(project.id, chat.id, "first")
    note.content = "changed"
    edited = store.edit_note(note.id, "edited")
    assert edited is not None
    edited.content = "changed"
    (added,) = store.replace_chat_notes(
        chat.id, keep_ids={note.id}, add=["second"], expected_project_id=project.id
    )
    added.content = "changed"

    stored_project = store.get_project(project.id)
    stored_chat = store.get_chat(chat.id)
    assert stored_project is not None and stored_project.name == "P"
    assert stored_chat is not None and stored_chat.title == "Renamed"
    assert [n.content for n in store.list_notes(project.id)] == ["edited", "second"]


def test_read_objects_are_copies(store: ChatStore) -> None:
    """Changing an object a read returned never changes what the store holds."""
    project = store.create_project("P")
    chat = store.create_chat(project.id, title="Plan")
    store.append_message(chat.id, Message(role="user", content="hello"))
    store.set_tool_policy("web_search", "project", project.id, True)

    fetched_project = store.get_project(project.id)
    assert fetched_project is not None
    fetched_project.name = "changed"
    store.list_projects().items[0].name = "changed"
    fetched_chat = store.get_chat(chat.id)
    assert fetched_chat is not None
    fetched_chat.title = "changed"
    store.list_messages(chat.id).items[0].content = "changed"
    policy = store.get_tool_policy("web_search", "project", project.id)
    assert policy is not None
    policy.enabled = False
    store.list_tool_policies()[0].enabled = False

    stored_project = store.get_project(project.id)
    stored_chat = store.get_chat(chat.id)
    stored_policy = store.get_tool_policy("web_search", "project", project.id)
    assert stored_project is not None and stored_project.name == "P"
    assert stored_chat is not None and stored_chat.title == "Plan"
    assert [m.content for m in store.list_messages(chat.id).items] == ["hello"]
    assert stored_policy is not None and stored_policy.enabled is True


def _raw_sealed_values(url: str) -> list[str]:
    """Read every sealed chat and note column straight from the database, unopened.

    Arguments:
        url: The store's synchronous database URL.

    Returns:
        Each non-null ``chats.title``, ``chats.notes_block`` and
        ``project_notes.content`` value as stored.
    """
    import sqlalchemy as sa

    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            chats = connection.execute(sa.text("SELECT title, notes_block FROM chats")).all()
            notes = connection.execute(sa.text("SELECT content FROM project_notes")).all()
    finally:
        engine.dispose()
    return [str(value) for row in [*chats, *notes] for value in row if value is not None]


def test_core_update_writes_are_sealed_at_rest(
    factory: _Factory, encrypted_store: ChatStore
) -> None:
    """The store's Core ``UPDATE`` writes seal their values, not only the ORM inserts.

    A round trip cannot show this: an unsealed value reads back unchanged. So the
    raw column values are read past the store and checked for the plaintext.
    """
    project = encrypted_store.create_project("P")
    chat = encrypted_store.create_chat(project.id, title="stand-in words")
    assert encrypted_store.replace_chat_title(chat.id, "stand-in words", "the secret title")
    encrypted_store.update_chat(chat.id, shared=True, default_project_id=None)
    note = encrypted_store.add_note(project.id, chat.id, "the secret note")
    encrypted_store.edit_note(note.id, "the secret edit")
    encrypted_store.replace_chat_notes(
        chat.id, keep_ids={note.id}, add=["the secret extraction"], expected_project_id=project.id
    )
    assert encrypted_store.start_notes_session(chat.id, at=2.0) == (
        notes_block("the secret edit", "the secret extraction")
    )
    assert factory.url is not None

    raw = _raw_sealed_values(factory.url)

    assert len(raw) == 4
    for value in raw:
        assert value.startswith("sotto:enc:v1:"), value
        assert "secret" not in value, value
    if factory.url.startswith("sqlite"):
        # The file itself, write-ahead log included, never held the words either.
        encrypted_store.close()
        path = Path(factory.url.split("///", 1)[1])
        on_disk = b"".join(
            candidate.read_bytes()
            for candidate in (path, path.with_name(f"{path.name}-wal"))
            if candidate.exists()
        )
        assert b"secret" not in on_disk


def test_sqlite_share_check_holds_until_its_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On SQLite a share's check stands until it writes, so a racing move wins cleanly.

    pysqlite opens its transaction only at the first write, so without the store
    taking the write lock first, the chat read for the share check would sit
    outside the transaction: a move into the default project committed right after
    it would be overruled by the share, leaving a shared chat in the default
    project. Here the move is started from another thread while the share sits
    between its check and its write. It must wait for the share to commit, and
    then make the chat private as it moves it.
    """
    from orchestrator import sql_store

    store = build_store(f"sqlite+pysqlite:///{tmp_path / 'race.db'}")
    real = store.create_project("Real")
    default = store.create_project("default")
    chat = store.create_chat(real.id)
    real_plan = sql_store.plan_chat_update
    mover: list[threading.Thread] = []
    errors: list[BaseException] = []

    def move() -> None:
        try:
            store.update_chat(chat.id, project_id=default.id, default_project_id=default.id)
        except BaseException as exc:  # pragma: no cover - reported by the assertion below
            errors.append(exc)

    def plan_then_race(*args: object, **kwargs: object) -> object:
        if not mover:
            mover.append(threading.Thread(target=move))
            mover[0].start()
            # Give the move every chance to commit before the share writes.
            mover[0].join(timeout=0.5)
        return real_plan(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sql_store, "plan_chat_update", plan_then_race)
    try:
        store.update_chat(chat.id, shared=True, default_project_id=default.id)
        mover[0].join(timeout=10)
    finally:
        store.close()

    assert not mover[0].is_alive()
    assert errors == []
    reopened = build_store(f"sqlite+pysqlite:///{tmp_path / 'race.db'}")
    try:
        final = reopened.get_chat(chat.id)
    finally:
        reopened.close()
    assert final is not None
    assert (final.project_id, final.shared) == (default.id, False)


# --- Idempotent turns (api.md 7.7, issue #445) -------------------------------

_TURN = "01JTESTTURN0000000000000AB"
_OTHER_TURN = "01JTESTTURN0000000000000CD"


def test_turn_message_is_stored_once_per_chat(store: ChatStore) -> None:
    """The same (chat, turn id) stores once; the same id in another chat stores again."""
    project = store.create_project("P")
    chat_a = store.create_chat(project.id)
    chat_b = store.create_chat(project.id)

    first, created_first = store.append_turn_message(
        chat_a.id, Message(role="user", content="hi", turn_id=_TURN)
    )
    again, created_again = store.append_turn_message(
        chat_a.id, Message(role="user", content="hi", turn_id=_TURN)
    )
    _, created_other_chat = store.append_turn_message(
        chat_b.id, Message(role="user", content="hi", turn_id=_TURN)
    )

    assert (created_first, created_again, created_other_chat) == (True, False, True)
    assert again.id == first.id
    assert again.turn_id == _TURN
    assert len(store.list_messages(chat_a.id).items) == 1
    assert len(store.list_messages(chat_b.id).items) == 1


def test_turn_message_needs_a_known_chat_and_a_turn_id(store: ChatStore) -> None:
    """An unknown chat is a KeyError and a missing turn id a ValueError."""
    with pytest.raises(KeyError):
        store.append_turn_message("ghost", Message(role="user", content="hi", turn_id=_TURN))
    chat = store.create_chat()
    with pytest.raises(ValueError):
        store.append_turn_message(chat.id, Message(role="user", content="hi"))


def test_turn_message_race_creates_exactly_one(store: ChatStore) -> None:
    """Racing writers with one (chat, turn id) leave one row; the losers get the winner's."""
    chat = store.create_chat(store.create_project("P").id)
    barrier = threading.Barrier(8)
    outcomes: list[tuple[str, bool]] = []
    errors: list[BaseException] = []

    def claim() -> None:
        try:
            barrier.wait()
            message, created = store.append_turn_message(
                chat.id, Message(role="user", content="hi", turn_id=_TURN)
            )
            outcomes.append((message.id, created))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=claim) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert [created for _, created in outcomes].count(True) == 1
    assert len({message_id for message_id, _ in outcomes}) == 1
    assert len(store.list_messages(chat.id).items) == 1


def test_turn_reply_is_the_assistant_message_after_the_keyed_one(store: ChatStore) -> None:
    """No reply until an assistant message directly follows the keyed user message."""
    chat = store.create_chat(store.create_project("P").id)
    store.append_turn_message(
        chat.id, Message(role="user", content="hi", turn_id=_TURN, created_at=1.0)
    )
    assert store.get_turn_reply(chat.id, _TURN) is None

    store.append_message(
        chat.id,
        Message(role="assistant", content="hello", created_at=2.0, finish_reason="length"),
    )

    reply = store.get_turn_reply(chat.id, _TURN)
    assert reply is not None
    assert (reply.text, reply.finish_reason) == ("hello", "length")
    assert store.get_turn_reply(chat.id, _OTHER_TURN) is None
    assert store.get_turn_reply("ghost", _TURN) is None
    # The reply never shows in a message listing as a finish reason or turn id.
    assert [m.role for m in store.list_messages(chat.id).items] == ["user", "assistant"]


def test_turn_reply_skips_a_later_turns_reply(store: ChatStore) -> None:
    """A reply that belongs to a later keyed message is not the earlier turn's reply."""
    chat = store.create_chat(store.create_project("P").id)
    store.append_turn_message(
        chat.id, Message(role="user", content="a", turn_id=_TURN, created_at=1.0)
    )
    store.append_turn_message(
        chat.id, Message(role="user", content="b", turn_id=_OTHER_TURN, created_at=2.0)
    )
    store.append_message(chat.id, Message(role="assistant", content="to b", created_at=3.0))

    assert store.get_turn_reply(chat.id, _TURN) is None
    reply = store.get_turn_reply(chat.id, _OTHER_TURN)
    assert reply is not None and reply.text == "to b"


def _battery(level: int = 80) -> TurnToolCall:
    return TurnToolCall(
        tool_name="get_battery", arguments={}, status="ok", output={"level": level}, error=None
    )


def test_turn_tool_calls_round_trip_replace_and_list(store: ChatStore) -> None:
    """A recorded call reads back by (chat, turn, index); put replaces; list shows all."""
    chat = store.create_chat(store.create_project("P").id)
    denied = TurnToolCall(
        tool_name="send_sms",
        arguments={"to": "+1", "body": "x"},
        status="denied",
        error={"code": "denied", "message": "no"},
        decision="denied",
    )
    assert store.get_turn_tool_call(chat.id, _TURN, 0) is None
    assert store.list_turn_tool_calls(chat.id, _TURN) == {}

    store.put_turn_tool_call(chat.id, _TURN, 0, _battery(80))
    store.put_turn_tool_call(chat.id, _TURN, 1, denied)

    assert store.get_turn_tool_call(chat.id, _TURN, 0) == _battery(80)
    assert store.get_turn_tool_call(chat.id, _TURN, 1) == denied
    assert store.get_turn_tool_call(chat.id, _OTHER_TURN, 0) is None
    assert store.list_turn_tool_calls(chat.id, _TURN) == {0: _battery(80), 1: denied}

    store.put_turn_tool_call(chat.id, _TURN, 0, _battery(5))
    assert store.get_turn_tool_call(chat.id, _TURN, 0) == _battery(5)
    with pytest.raises(KeyError):
        store.put_turn_tool_call("ghost", _TURN, 0, _battery())


def test_turn_tool_calls_go_with_their_chat_and_project(store: ChatStore) -> None:
    """Deleting a chat, or its project, removes its recorded tool calls."""
    project = store.create_project("P")
    chat = store.create_chat(project.id)
    store.put_turn_tool_call(chat.id, _TURN, 0, _battery())
    store.delete_chat(chat.id)
    assert store.get_turn_tool_call(chat.id, _TURN, 0) is None

    other = store.create_chat(project.id)
    store.put_turn_tool_call(other.id, _TURN, 0, _battery())
    store.delete_project(project.id)
    assert store.get_turn_tool_call(other.id, _TURN, 0) is None


def test_turn_tool_calls_are_sealed_at_rest(encrypted_store: ChatStore, factory: _Factory) -> None:
    """Under store encryption a recorded call round-trips and is ciphertext on disk."""
    import sqlalchemy as sa

    chat = encrypted_store.create_chat(encrypted_store.create_project("P").id)
    record = TurnToolCall(
        tool_name="send_sms",
        arguments={"to": "+15551234567", "body": "confidential words"},
        status="ok",
        output={"sent": "private receipt"},
    )
    encrypted_store.put_turn_tool_call(chat.id, _TURN, 0, record)
    # An in-place replacement is sealed again, not left as the old value.
    record = TurnToolCall(
        tool_name="send_sms",
        arguments={"to": "+15551234567", "body": "confidential words"},
        status="ok",
        output={"sent": "second private receipt"},
    )
    encrypted_store.put_turn_tool_call(chat.id, _TURN, 0, record)

    assert encrypted_store.get_turn_tool_call(chat.id, _TURN, 0) == record
    assert factory.url is not None
    engine = sa.create_engine(factory.url)
    try:
        with engine.connect() as connection:
            raw = connection.execute(sa.text("SELECT outcome FROM turn_tool_calls")).scalar_one()
    finally:
        engine.dispose()
    for secret in ("+15551234567", "confidential words", "private receipt"):
        assert secret not in str(raw)


# --- Phone-reported local turns (fast-path design section 2) -------------------------

_PEER = "aa" * 32
_OTHER_PEER = "bb" * 32


def test_append_message_takes_a_caller_supplied_time(store: ChatStore) -> None:
    """A message stored later but stamped earlier lists in created_at order."""
    chat = store.create_chat(store.create_project("P").id)
    store.append_message(chat.id, Message(role="user", content="late", created_at=50.0))
    store.append_message(chat.id, Message(role="user", content="early"), created_at=10.0)

    listed = store.list_messages(chat.id).items
    assert [(m.content, m.created_at) for m in listed] == [("early", 10.0), ("late", 50.0)]


def test_local_turn_stores_both_messages_at_the_phones_time(store: ChatStore) -> None:
    """The user message is at occurred_at, the reply 1 ms later, neither counted as a turn."""
    chat = store.create_chat(store.create_project("P").id, hidden=True, origin="wake")
    before = store.get_chat(chat.id)
    assert before is not None

    created = store.record_local_turn(
        chat.id, _PEER, _TURN, "set a timer", "Timer set.", occurred_at=before.last_activity_at + 90
    )

    assert created is True
    listed = store.list_messages(chat.id).items
    assert [(m.role, m.content) for m in listed] == [
        ("user", "set a timer"),
        ("assistant", "Timer set."),
    ]
    assert listed[0].created_at == pytest.approx(before.last_activity_at + 90)
    assert listed[1].created_at == pytest.approx(before.last_activity_at + 90.001)
    after = store.get_chat(chat.id)
    assert after is not None
    assert after.user_turns == before.user_turns
    assert after.hidden is True
    assert after.last_activity_at == pytest.approx(before.last_activity_at + 90)


def test_local_turn_never_moves_last_activity_back(store: ChatStore) -> None:
    """A record older than the chat's last activity leaves last_activity_at alone."""
    chat = store.create_chat(store.create_project("P").id)
    store.record_turn(chat.id, at=9e9, promote_if_app_turn=True, promote_after_user_turns=3)

    store.record_local_turn(chat.id, _PEER, _TURN, "pause", "Paused.", occurred_at=4000.0)

    after = store.get_chat(chat.id)
    assert after is not None
    assert after.last_activity_at == 9e9


def test_local_turn_is_stored_once_per_peer_and_turn(store: ChatStore) -> None:
    """A retry stores nothing; another peer with the same turn id is a different record."""
    chat = store.create_chat(store.create_project("P").id)

    first = store.record_local_turn(chat.id, _PEER, _TURN, "a", "b", occurred_at=100.0)
    again = store.record_local_turn(chat.id, _PEER, _TURN, "a", "b", occurred_at=100.0)
    other_peer = store.record_local_turn(chat.id, _OTHER_PEER, _TURN, "a", "b", occurred_at=100.0)

    assert (first, again, other_peer) == (True, False, True)
    assert len(store.list_messages(chat.id).items) == 4
    assert store.get_local_turn_chat(_PEER, _TURN) == chat.id
    assert store.get_local_turn_chat(_PEER, _OTHER_TURN) is None


def test_local_turn_needs_a_known_chat_and_leaves_no_ledger_row(store: ChatStore) -> None:
    """An unknown chat is a KeyError and the turn id stays free."""
    with pytest.raises(KeyError):
        store.record_local_turn("ghost", _PEER, _TURN, "a", "b", occurred_at=100.0)
    assert store.get_local_turn_chat(_PEER, _TURN) is None


def test_a_chat_deleted_after_the_check_is_a_key_error_not_an_integrity_error(
    factory: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A foreign key violation with no ledger row means the chat vanished: KeyError."""
    if not factory.durable:
        pytest.skip("only the SQL store can pass the existence check and then fail the key")
    from sqlalchemy.orm import Session

    from orchestrator.sql_store import ChatRow

    store = factory.open()
    real_get = Session.get

    def lying_get(self: Session, entity: type, ident: object, *a: object, **k: object) -> object:
        if entity is ChatRow:
            return object()  # the chat "exists" at the check, then is gone at the insert
        return real_get(self, entity, ident, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Session, "get", lying_get)

    with pytest.raises(KeyError):
        store.record_local_turn("ghost", _PEER, _TURN, "a", "b", occurred_at=100.0)
    monkeypatch.undo()
    assert store.get_local_turn_chat(_PEER, _TURN) is None


def test_local_turn_race_creates_exactly_one(store: ChatStore) -> None:
    """Two or more sends of one record racing store one exchange."""
    chat = store.create_chat(store.create_project("P").id)
    barrier = threading.Barrier(8)
    results: list[bool] = []
    errors: list[BaseException] = []

    def send() -> None:
        try:
            barrier.wait()
            results.append(
                store.record_local_turn(chat.id, _PEER, _TURN, "a", "b", occurred_at=9.0)
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=send) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert results.count(True) == 1
    assert len(store.list_messages(chat.id).items) == 2


def test_local_turn_goes_with_its_chat_and_project(store: ChatStore) -> None:
    """Deleting the chat, or its project, frees the turn id."""
    project = store.create_project("P")
    chat_a = store.create_chat(project.id)
    chat_b = store.create_chat(project.id)
    store.record_local_turn(chat_a.id, _PEER, _TURN, "a", "b", occurred_at=9.0)
    store.record_local_turn(chat_b.id, _PEER, _OTHER_TURN, "a", "b", occurred_at=9.0)

    store.delete_chat(chat_a.id)
    assert store.get_local_turn_chat(_PEER, _TURN) is None
    assert store.get_local_turn_chat(_PEER, _OTHER_TURN) == chat_b.id

    store.delete_project(project.id)
    assert store.get_local_turn_chat(_PEER, _OTHER_TURN) is None


def test_local_turn_messages_are_sealed_at_rest(
    encrypted_store: ChatStore, factory: _Factory
) -> None:
    """The ledger holds ids only; the words live in the sealed messages column."""
    import sqlalchemy as sa

    chat = encrypted_store.create_chat(encrypted_store.create_project("P").id)
    encrypted_store.record_local_turn(
        chat.id, _PEER, _TURN, "private words said", "private reply", occurred_at=9.0
    )

    assert factory.url is not None
    engine = sa.create_engine(factory.url)
    try:
        with engine.connect() as connection:
            raw = str(connection.execute(sa.text("SELECT content FROM messages")).fetchall())
            ledger = str(connection.execute(sa.text("SELECT * FROM local_turns")).fetchall())
    finally:
        engine.dispose()
    assert "private" not in raw
    assert "private" not in ledger


# --- The store key canary (issue #372) ----------------------------------------------


def test_canary_is_absent_on_a_fresh_store(store: ChatStore) -> None:
    """A store that never saw an unlock holds no canary."""
    assert store.read_canary() is None


def test_write_canary_round_trips_and_is_insert_if_absent(store: ChatStore) -> None:
    """The first write lands and reports it; a second write loses and changes nothing."""
    assert store.write_canary("envelope-one") is True
    assert store.read_canary() == "envelope-one"
    assert store.write_canary("envelope-two") is False
    assert store.read_canary() == "envelope-one"


def test_replace_canary_overwrites_and_creates(store: ChatStore) -> None:
    """Rotation's replace swaps the envelope, and works with none stored yet."""
    store.replace_canary("first")
    assert store.read_canary() == "first"
    store.replace_canary("second")
    assert store.read_canary() == "second"


def test_canary_survives_reopen(factory: _Factory) -> None:
    """A durable backend still holds the canary after a reopen."""
    if not factory.durable:
        pytest.skip("in-memory store does not persist")
    first = factory.open()
    first.write_canary("kept")
    first.close()
    assert factory.open().read_canary() == "kept"


def test_canary_is_stored_plain_so_it_reads_while_locked(factory: _Factory) -> None:
    """The envelope is not sealed by a column type: a locked process reads it back."""
    store = factory.open()
    crypto.configure(enabled=True)
    try:
        crypto.unlock(bytes(range(32)))
        envelope = crypto.encrypt("canary")
        store.write_canary(envelope)
        crypto.lock()
        assert store.read_canary() == envelope
    finally:
        crypto.reset_for_test()


def test_sealed_samples_is_empty_without_sealed_rows(store: ChatStore) -> None:
    """No sealed value exists when encryption never ran."""
    chat = store.create_chat(title="plain")
    store.append_message(chat.id, Message(role="user", content="hello"))
    assert store.sealed_samples() == []


def test_replace_canary_if_swaps_only_a_matching_envelope(store: ChatStore) -> None:
    """The guarded replace is a compare-and-swap: a stale expectation changes nothing."""
    store.write_canary("damaged")
    assert store.replace_canary_if("damaged", "repaired") is True
    assert store.read_canary() == "repaired"
    assert store.replace_canary_if("damaged", "other") is False
    assert store.read_canary() == "repaired"


def test_replace_canary_if_on_an_absent_canary_changes_nothing(store: ChatStore) -> None:
    """With no canary stored there is nothing to match, so nothing is written."""
    assert store.replace_canary_if("damaged", "repaired") is False
    assert store.read_canary() is None
