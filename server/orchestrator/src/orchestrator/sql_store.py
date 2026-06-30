"""SQLAlchemy-backed ChatStore and the store-selection factory.

``SqlChatStore`` implements the :class:`~orchestrator.store.ChatStore` contract
on top of the declarative schema in :mod:`orchestrator.models`. It is the native
SQLite store and, pointed at a Postgres URL, the container store: one class, one
schema, one set of Alembic migrations.

The store is synchronous, matching the contract, so it drives a synchronous
SQLAlchemy engine. Foreign-key behavior (KeyError on an unknown project or chat)
is enforced in Python here so it is identical across dialects even where SQLite
would not enforce the constraint itself.

:func:`build_store` is the one place ``main.py`` calls to choose a backend from a
database URL: ``memory`` yields the in-memory store, anything else yields a
migrated ``SqlChatStore``.
"""

from __future__ import annotations

import time
import uuid

from sqlalchemy import Select, select, tuple_
from sqlalchemy.orm import sessionmaker

from orchestrator.db import make_engine, resolve_database_url, run_migrations, to_sync_url
from orchestrator.models import Chat as ChatRow
from orchestrator.models import Message as MessageRow
from orchestrator.models import Project as ProjectRow
from orchestrator.store import (
    UNSET,
    Chat,
    ChatId,
    ChatStore,
    InMemoryChatStore,
    Message,
    Page,
    Project,
    ProjectId,
    _Unset,
    decode_cursor,
    encode_cursor,
)

# Database backends the SqlChatStore supports, keyed by the URL scheme prefix.
# The scheme is authoritative (config-and-secrets spec section 8): ``sqlite``
# selects the native store, ``postgresql`` the container store, and anything else
# is a startup error rather than a late connection failure.
_SUPPORTED_SCHEMES = frozenset({"sqlite", "postgresql"})


class SqlChatStore(ChatStore):
    """A durable ChatStore backed by SQLAlchemy (SQLite or Postgres)."""

    def __init__(self, db_url: str) -> None:
        """Open the store against a synchronous database URL.

        Arguments:
            db_url: A SQLAlchemy URL. Async drivers are normalized to sync.
        """
        self._engine = make_engine(to_sync_url(db_url))
        self._session_factory = sessionmaker(bind=self._engine)

    # --- Projects ----------------------------------------------------------

    def create_project(
        self,
        name: str,
        instructions: str | None = None,
        tool_overrides: dict[str, bool] | None = None,
    ) -> Project:
        """Create and persist a new project. See ChatStore.create_project."""
        project = Project(
            id=str(uuid.uuid4()),
            name=name,
            instructions=instructions,
            tool_overrides=dict(tool_overrides or {}),
            created_at=time.time(),
        )
        with self._session_factory.begin() as session:
            session.add(
                ProjectRow(
                    id=project.id,
                    name=project.name,
                    instructions=project.instructions,
                    tool_overrides=project.tool_overrides,
                    created_at=project.created_at,
                )
            )
        return project

    def get_project(self, project_id: ProjectId) -> Project | None:
        """Fetch a project by identifier. See ChatStore.get_project."""
        with self._session_factory() as session:
            row = session.get(ProjectRow, project_id)
            return _to_project(row) if row is not None else None

    def list_projects(self, limit: int = 50, cursor: str | None = None) -> Page[Project]:
        """List projects, most recent first. See ChatStore.list_projects."""
        stmt = select(ProjectRow).order_by(ProjectRow.created_at.desc(), ProjectRow.id.desc())
        stmt = _apply_cursor(stmt, ProjectRow, cursor, descending=True)
        with self._session_factory() as session:
            rows = session.execute(stmt.limit(limit + 1)).scalars().all()
        return _page([_to_project(r) for r in rows], limit)

    # --- Chats -------------------------------------------------------------

    def create_chat(
        self,
        project_id: ProjectId | None = None,
        title: str | None = None,
    ) -> Chat:
        """Create and persist a new chat. See ChatStore.create_chat."""
        chat = Chat(
            id=str(uuid.uuid4()),
            project_id=project_id,
            title=title,
            created_at=time.time(),
        )
        with self._session_factory.begin() as session:
            if project_id is not None and session.get(ProjectRow, project_id) is None:
                raise KeyError(f"unknown project: {project_id}")
            session.add(
                ChatRow(
                    id=chat.id,
                    project_id=chat.project_id,
                    title=chat.title,
                    created_at=chat.created_at,
                )
            )
        return chat

    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier. See ChatStore.get_chat."""
        with self._session_factory() as session:
            row = session.get(ChatRow, chat_id)
            return _to_chat(row) if row is not None else None

    def list_chats(
        self,
        project_id: ProjectId | None | _Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Chat]:
        """List chats, most recent first. See ChatStore.list_chats."""
        stmt = select(ChatRow).order_by(ChatRow.created_at.desc(), ChatRow.id.desc())
        if not isinstance(project_id, _Unset):
            stmt = stmt.where(ChatRow.project_id == project_id)
        stmt = _apply_cursor(stmt, ChatRow, cursor, descending=True)
        with self._session_factory() as session:
            rows = session.execute(stmt.limit(limit + 1)).scalars().all()
        return _page([_to_chat(r) for r in rows], limit)

    # --- Messages ----------------------------------------------------------

    def append_message(self, chat_id: ChatId, message: Message) -> Message:
        """Append a message to a chat. See ChatStore.append_message."""
        with self._session_factory.begin() as session:
            if session.get(ChatRow, chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if not message.id:
                message.id = str(uuid.uuid4())
            message.chat_id = chat_id
            session.add(
                MessageRow(
                    id=message.id,
                    chat_id=message.chat_id,
                    role=message.role,
                    content=message.content,
                    created_at=message.created_at,
                )
            )
        return message

    def list_messages(
        self, chat_id: ChatId, limit: int = 50, cursor: str | None = None
    ) -> Page[Message]:
        """List a chat's messages chronologically. See ChatStore.list_messages."""
        stmt = (
            select(MessageRow)
            .where(MessageRow.chat_id == chat_id)
            .order_by(MessageRow.created_at.asc(), MessageRow.id.asc())
        )
        with self._session_factory() as session:
            if session.get(ChatRow, chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}")
            # Decode the cursor only after the chat is known to exist, so an
            # unknown chat reports 404 (KeyError) rather than a 400 from a
            # malformed cursor, matching InMemoryChatStore and the data-and-rest.md
            # section 5 behavioral-parity contract.
            stmt = _apply_cursor(stmt, MessageRow, cursor, descending=False)
            rows = session.execute(stmt.limit(limit + 1)).scalars().all()
        return _page([_to_message(r) for r in rows], limit)


def _apply_cursor(stmt: Select, row_type: type, cursor: str | None, *, descending: bool) -> Select:
    """Add a keyset ``WHERE`` to a statement from an opaque cursor.

    The cursor encodes the previous page's last ``(created_at, id)``. A row-value
    comparison selects rows strictly after it in the statement's order, which is
    portable across SQLite and Postgres.

    Arguments:
        stmt: The base select, already ordered.
        row_type: The mapped row class being queried.
        cursor: The opaque cursor, or None for the first page.
        descending: Whether the ordering is descending.

    Returns:
        The statement with the cursor predicate applied.
    """
    if cursor is None:
        return stmt
    created_at, item_id = decode_cursor(cursor)
    key = tuple_(row_type.created_at, row_type.id)
    bound = tuple_(created_at, item_id)
    return stmt.where(key < bound if descending else key > bound)


def _page[T](rows: list[T], limit: int) -> Page[T]:
    """Trim an over-fetched row list to a page and mint the next cursor.

    The query fetches ``limit + 1`` rows; the extra row, if present, signals more
    pages and is dropped from the returned page.

    Arguments:
        rows: Up to ``limit + 1`` ordered result objects.
        limit: The requested page size.

    Returns:
        A page of at most ``limit`` rows, with a next_cursor when more remain.
    """
    has_more = len(rows) > limit
    window = rows[:limit]
    next_cursor = None
    if has_more and window:
        last = window[-1]
        next_cursor = encode_cursor(last.created_at, last.id)  # type: ignore[attr-defined]
    return Page(items=window, next_cursor=next_cursor)


def _to_project(row: ProjectRow) -> Project:
    """Map a project row to its dataclass."""
    return Project(
        id=row.id,
        name=row.name,
        instructions=row.instructions,
        tool_overrides=dict(row.tool_overrides or {}),
        created_at=row.created_at,
    )


def _to_chat(row: ChatRow) -> Chat:
    """Map a chat row to its dataclass (messages are not embedded)."""
    return Chat(
        id=row.id,
        project_id=row.project_id,
        title=row.title,
        created_at=row.created_at,
    )


def _to_message(row: MessageRow) -> Message:
    """Map a message row to its dataclass."""
    return Message(
        role=row.role,
        content=row.content,
        id=row.id,
        chat_id=row.chat_id,
        created_at=row.created_at,
    )


def build_store(db_url: str | None = None) -> ChatStore:
    """Select and build the process-wide ChatStore from a database URL.

    The literal URL ``memory`` yields an :class:`InMemoryChatStore` for throwaway
    runs and tests. A ``sqlite`` or ``postgresql`` URL yields a
    :class:`SqlChatStore` after applying the Alembic schema, so a fresh install
    and an upgraded one converge with no manual step. Any other scheme is a
    startup error (config-and-secrets spec section 8): the scheme is the only
    thing that chooses the engine, so an unrecognized one must fail loudly rather
    than surface as a late connection error. When ``db_url`` is None it is
    resolved from the environment (:func:`~orchestrator.db.resolve_database_url`).

    Arguments:
        db_url: A SQLAlchemy URL, the literal ``memory``, or None to resolve from
            the environment.

    Returns:
        The selected, ready-to-use ChatStore.

    Raises:
        ValueError: If the URL scheme is neither ``sqlite`` nor ``postgresql``
            (nor the literal ``memory``).
    """
    url = db_url if db_url is not None else resolve_database_url()
    if url == "memory":
        return InMemoryChatStore()
    scheme = url.partition("+")[0].partition("://")[0]
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"unsupported DATABASE_URL scheme: {scheme!r}; expected one of "
            "'sqlite', 'postgresql', or the literal 'memory'"
        )
    sync_url = to_sync_url(url)
    run_migrations(sync_url)
    return SqlChatStore(sync_url)
