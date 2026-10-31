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
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from orchestrator import crypto
from orchestrator.db import to_sync_url
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.sql_store import build_store
from orchestrator.store import (
    UNSET,
    ChatStore,
    InMemoryChatStore,
    Message,
)


@dataclass(slots=True)
class _Factory:
    """A reusable way to open a fresh or reopened store of one backend.

    Arguments:
        open: Callable returning a ChatStore pointed at the same target. Calling
            it twice against a durable backend reopens the same database.
        durable: Whether the backend persists across reopen.
    """

    open: Callable[[], ChatStore]
    durable: bool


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
        yield _Factory(open=lambda: build_store(db_url), durable=True)
        return

    pg_url = _require_pg_url()
    _reset_postgres(to_sync_url(pg_url))
    yield _Factory(open=lambda: build_store(pg_url), durable=True)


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
