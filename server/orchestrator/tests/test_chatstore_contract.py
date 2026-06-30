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

from orchestrator.db import to_sync_url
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
    assert created.tool_overrides == {"send_sms": True}
    assert created.id  # Behavior 1: an id is assigned.
    assert created.created_at > 0  # Behavior 2: created_at is set.
    assert store.get_project(created.id) == created
    listed = [p for p in store.list_projects().items if p.id == created.id]
    assert listed == [created]


def test_project_defaults(store: ChatStore) -> None:
    """Optional project fields default to null instructions and empty overrides."""
    created = store.create_project("Home")
    assert created.instructions is None
    assert created.tool_overrides == {}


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


@pytest.mark.postgres
def test_tool_overrides_round_trip_postgres() -> None:
    """tool_overrides survives a reopen on Postgres, field-for-field (the JSON column).

    Behavior 4 specialized to the container variant: a non-empty
    ``tool_overrides`` mapping written through the JSON column must read back
    equal after reopening the store against the same Postgres URL.
    """
    pg_url = _require_pg_url()
    _reset_postgres(to_sync_url(pg_url))

    overrides = {"send_sms": True, "make_call": False, "read_calendar": True}
    store = build_store(pg_url)
    project = store.create_project("Ops", instructions="careful", tool_overrides=overrides)

    reopened = build_store(pg_url)
    got = reopened.get_project(project.id)
    assert got is not None
    assert got.tool_overrides == overrides
    assert got == project
