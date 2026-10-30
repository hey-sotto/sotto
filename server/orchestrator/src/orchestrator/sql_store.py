# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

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
from collections.abc import Sequence

from sqlalchemy import Select, Text, delete, func, or_, select, tuple_, type_coerce, update
from sqlalchemy.orm import Session, sessionmaker

from orchestrator.db import make_engine, resolve_database_url, run_migrations, to_sync_url
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.models import Chat as ChatRow
from orchestrator.models import Message as MessageRow
from orchestrator.models import Project as ProjectRow
from orchestrator.models import ToolPolicy as ToolPolicyRow
from orchestrator.store import (
    UNSET,
    Chat,
    ChatId,
    ChatStore,
    ConfirmPolicy,
    InMemoryChatStore,
    Message,
    Page,
    Project,
    ProjectId,
    ResolvedToolPolicy,
    ToolPolicy,
    ToolScope,
    _Unset,
    decode_cursor,
    encode_cursor,
    resolve_enablement,
    split_policies,
    validate_tool_policy,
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

    def close(self) -> None:
        """Dispose the engine, releasing the database connections (issue #312)."""
        self._engine.dispose()

    # --- Projects ----------------------------------------------------------

    def create_project(
        self,
        name: str,
        instructions: str | None = None,
        tool_overrides: dict[str, bool] | None = None,
        memory_overrides: MemoryOverrides | None = None,
    ) -> Project:
        """Create and persist a new project. See ChatStore.create_project."""
        project = Project(
            id=str(uuid.uuid4()),
            name=name,
            instructions=instructions,
            memory_overrides=memory_overrides or MemoryOverrides(),
            created_at=time.time(),
        )
        with self._session_factory.begin() as session:
            session.add(
                ProjectRow(
                    id=project.id,
                    name=project.name,
                    instructions=project.instructions,
                    # The legacy column is kept for the schema (and a reversible
                    # migration) but never read: overrides are policy rows.
                    tool_overrides={},
                    memory_overrides=project.memory_overrides.to_dict(),
                    created_at=project.created_at,
                )
            )
            session.flush()
            _replace_project_overrides(session, project.id, tool_overrides or {})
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

    def update_project(
        self,
        project_id: ProjectId,
        name: str | _Unset = UNSET,
        instructions: str | None | _Unset = UNSET,
        tool_overrides: dict[str, bool] | _Unset = UNSET,
        memory_overrides: MemoryOverrides | _Unset = UNSET,
    ) -> Project:
        """Update a project's mutable fields. See ChatStore.update_project."""
        with self._session_factory.begin() as session:
            row = session.get(ProjectRow, project_id)
            if row is None:
                raise KeyError(f"unknown project: {project_id}")
            if not isinstance(name, _Unset):
                row.name = name
            if not isinstance(instructions, _Unset):
                row.instructions = instructions
            if not isinstance(tool_overrides, _Unset):
                _replace_project_overrides(session, project_id, tool_overrides)
            if not isinstance(memory_overrides, _Unset):
                row.memory_overrides = memory_overrides.to_dict()
            return _to_project(row)

    def project_tool_overrides(self, project_id: ProjectId) -> dict[str, bool]:
        """Derive the override map from project-scope rows. See ChatStore."""
        stmt = select(ToolPolicyRow).where(
            ToolPolicyRow.scope == "project", ToolPolicyRow.scope_id == project_id
        )
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
        return {row.tool_name: bool(row.enabled) for row in rows}

    def project_tool_overrides_many(
        self, project_ids: Sequence[ProjectId]
    ) -> dict[ProjectId, dict[str, bool]]:
        """Derive several override maps in one query. See ChatStore."""
        out: dict[ProjectId, dict[str, bool]] = {project_id: {} for project_id in project_ids}
        if not out:
            return out
        stmt = select(ToolPolicyRow).where(
            ToolPolicyRow.scope == "project", ToolPolicyRow.scope_id.in_(list(out))
        )
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
        for row in rows:
            out[row.scope_id][row.tool_name] = bool(row.enabled)
        return out

    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project and everything scoped to it. See ChatStore.delete_project.

        The whole cascade runs as Python-driven statements rather than a database
        ``ON DELETE`` rule, matching :meth:`delete_chat`, so the behavior is
        identical on SQLite (which does not enforce foreign keys by default) and
        Postgres. It also runs in one transaction, in child-before-parent order, so
        a Postgres foreign key is never left dangling mid-delete and a failure
        rolls the whole cascade back rather than half-deleting a project.
        """
        with self._session_factory.begin() as session:
            row = session.get(ProjectRow, project_id)
            if row is None:
                raise KeyError(f"unknown project: {project_id}")
            chat_ids = (
                session.execute(select(ChatRow.id).where(ChatRow.project_id == project_id))
                .scalars()
                .all()
            )
            if chat_ids:
                session.execute(delete(MessageRow).where(MessageRow.chat_id.in_(chat_ids)))
                session.execute(
                    delete(ToolPolicyRow).where(
                        ToolPolicyRow.scope == "chat",
                        ToolPolicyRow.scope_id.in_(chat_ids),
                    )
                )
                session.execute(delete(ChatRow).where(ChatRow.id.in_(chat_ids)))
            session.execute(
                delete(ToolPolicyRow).where(
                    ToolPolicyRow.scope == "project",
                    ToolPolicyRow.scope_id == project_id,
                )
            )
            session.delete(row)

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

    def delete_chat(self, chat_id: ChatId) -> None:
        """Delete a chat and everything scoped to it. See ChatStore.delete_chat.

        The messages and chat-scoped tool policies are removed in Python-driven
        statements rather than relying on a database cascade, so the behavior is
        identical on SQLite (which does not enforce the foreign key by default)
        and Postgres.
        """
        with self._session_factory.begin() as session:
            chat = session.get(ChatRow, chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            session.execute(delete(MessageRow).where(MessageRow.chat_id == chat_id))
            session.execute(
                delete(ToolPolicyRow).where(
                    ToolPolicyRow.scope == "chat",
                    ToolPolicyRow.scope_id == chat_id,
                )
            )
            session.delete(chat)

    def rename_chat(self, chat_id: ChatId, title: str | None) -> Chat:
        """Set a chat's title. See ChatStore.rename_chat."""
        with self._session_factory.begin() as session:
            row = session.get(ChatRow, chat_id)
            if row is None:
                raise KeyError(f"unknown chat: {chat_id}")
            row.title = title
            return _to_chat(row)

    def replace_chat_title(self, chat_id: ChatId, expected: str | None, title: str) -> bool:
        """Swap a chat's title if unchanged. See ChatStore.replace_chat_title.

        The title is sealed at rest when store encryption is on, and every seal has a
        fresh nonce, so ``expected`` cannot be compared in SQL. The stored value is
        read raw, opened and compared here, and the write is one ``UPDATE`` guarded
        on that exact stored value. Any rename committed in between, even one to the
        same words under encryption, changes the stored value, so the guard misses
        and nothing is written. A rename to exactly the expected words before the
        read is indistinguishable from no rename here; the orchestrator catches that
        case in-process (``chat_titles.pending_titles``).
        """
        stored = type_coerce(ChatRow.title, Text)  # the raw column, never opened or sealed
        title_type = ChatRow.__table__.c.title.type
        with self._session_factory.begin() as session:
            row = session.execute(select(stored).where(ChatRow.id == chat_id)).one_or_none()
            if row is None:
                return False
            raw = row[0]
            current = title_type.process_result_value(raw, self._engine.dialect)
            if current != expected:
                return False
            guard = stored.is_(None) if raw is None else stored == raw
            result = session.execute(
                update(ChatRow)
                .where(ChatRow.id == chat_id, guard)
                .values(title=title)
                .execution_options(synchronize_session=False)
            )
            return result.rowcount == 1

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

    # --- Tool policy -------------------------------------------------------

    def set_tool_policy(
        self,
        tool_name: str,
        scope: ToolScope,
        scope_id: str | None,
        enabled: bool,
        confirm: ConfirmPolicy | None = None,
        updated_at: float | None = None,
    ) -> ToolPolicy:
        """Upsert a tool policy. See ChatStore.set_tool_policy."""
        validate_tool_policy(scope, scope_id, confirm)
        policy = ToolPolicy(
            tool_name=tool_name,
            scope=scope,
            scope_id=scope_id,
            enabled=enabled,
            confirm=confirm,
            updated_at=updated_at if updated_at is not None else time.time(),
        )
        # Upsert by the scope key in Python so uniqueness (including the global
        # row, where a nullable scope_id is distinct under a SQL UNIQUE) holds
        # identically across dialects, matching the FK-in-Python approach above.
        with self._session_factory.begin() as session:
            row = _tool_policy_by_key(session, tool_name, scope, scope_id)
            if row is None:
                session.add(
                    ToolPolicyRow(
                        id=str(uuid.uuid4()),
                        tool_name=policy.tool_name,
                        scope=policy.scope,
                        scope_id=policy.scope_id,
                        enabled=policy.enabled,
                        confirm=policy.confirm,
                        updated_at=policy.updated_at,
                    )
                )
            else:
                row.enabled = policy.enabled
                row.confirm = policy.confirm
                row.updated_at = policy.updated_at
        return policy

    def get_tool_policy(
        self, tool_name: str, scope: ToolScope, scope_id: str | None
    ) -> ToolPolicy | None:
        """Fetch a tool policy by scope key. See ChatStore.get_tool_policy."""
        with self._session_factory() as session:
            row = _tool_policy_by_key(session, tool_name, scope, scope_id)
            return _to_tool_policy(row) if row is not None else None

    def delete_tool_policy(self, tool_name: str, scope: ToolScope, scope_id: str | None) -> bool:
        """Remove a tool policy row. See ChatStore.delete_tool_policy."""
        with self._session_factory.begin() as session:
            row = _tool_policy_by_key(session, tool_name, scope, scope_id)
            if row is None:
                return False
            session.delete(row)
            return True

    def list_tool_policies(self) -> list[ToolPolicy]:
        """List every tool policy. See ChatStore.list_tool_policies."""
        # Coalesce the nullable scope_id so the global row (null id) sorts before
        # the project and chat rows identically on SQLite and Postgres, matching
        # the in-memory backend's ``scope_id or ""`` ordering.
        stmt = select(ToolPolicyRow).order_by(
            ToolPolicyRow.tool_name,
            ToolPolicyRow.scope,
            func.coalesce(ToolPolicyRow.scope_id, ""),
        )
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
        return [_to_tool_policy(r) for r in rows]

    def resolve_tool_enablement(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> dict[str, bool]:
        """Resolve effective enablement. See ChatStore.resolve_tool_enablement."""
        project_id, policies = self._applicable_policies(project_id, chat_id)
        return resolve_enablement(policies, project_id=project_id, chat_id=chat_id)

    def resolve_tool_policy(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> ResolvedToolPolicy:
        """Read per-scope policy rows. See ChatStore.resolve_tool_policy."""
        project_id, policies = self._applicable_policies(project_id, chat_id)
        return split_policies(policies, project_id=project_id, chat_id=chat_id)

    def _applicable_policies(
        self, project_id: ProjectId | None, chat_id: ChatId | None
    ) -> tuple[ProjectId | None, list[ToolPolicy]]:
        """Load the policy rows that can apply to a project and chat in one query.

        Arguments:
            project_id: The owning project's id, or None.
            chat_id: The chat's id, or None. When given without a project, the
                chat's owning project is resolved.

        Returns:
            The effective project id and the candidate rows.
        """
        with self._session_factory() as session:
            if project_id is None and chat_id is not None:
                chat = session.get(ChatRow, chat_id)
                project_id = chat.project_id if chat is not None else None
            # Only the rows that can apply to this project and chat, so resolution
            # never scans the whole table.
            clauses = [ToolPolicyRow.scope == "global"]
            if project_id is not None:
                clauses.append(
                    (ToolPolicyRow.scope == "project") & (ToolPolicyRow.scope_id == project_id)
                )
            if chat_id is not None:
                clauses.append(
                    (ToolPolicyRow.scope == "chat") & (ToolPolicyRow.scope_id == chat_id)
                )
            stmt = select(ToolPolicyRow).where(or_(*clauses))
            rows = session.execute(stmt).scalars().all()
        return project_id, [_to_tool_policy(r) for r in rows]


def _replace_project_overrides(
    session: Session, project_id: ProjectId, overrides: dict[str, bool]
) -> None:
    """Make a project's policy rows exactly ``overrides``, inside the caller's session.

    A kept tool keeps its row's ``confirm`` override; a tool missing from the map has
    its row deleted, which means inherit. Runs in the caller's transaction so a
    failed update leaves the old rows intact.

    Arguments:
        session: The open transactional session.
        project_id: The project whose rows are replaced.
        overrides: The complete replacement map, tool name to enabled.
    """
    stmt = select(ToolPolicyRow).where(
        ToolPolicyRow.scope == "project", ToolPolicyRow.scope_id == project_id
    )
    existing = {row.tool_name: row for row in session.execute(stmt).scalars().all()}
    now = time.time()
    for tool_name, row in existing.items():
        if tool_name not in overrides:
            session.delete(row)
    for tool_name, enabled in overrides.items():
        row = existing.get(tool_name)
        if row is None:
            session.add(
                ToolPolicyRow(
                    id=str(uuid.uuid4()),
                    tool_name=tool_name,
                    scope="project",
                    scope_id=project_id,
                    enabled=enabled,
                    confirm=None,
                    updated_at=now,
                )
            )
        elif row.enabled != enabled:
            row.enabled = enabled
            row.updated_at = now


def _tool_policy_by_key(
    session: object, tool_name: str, scope: str, scope_id: str | None
) -> ToolPolicyRow | None:
    """Fetch the single policy row for a scope key, or None.

    The nullable ``scope_id`` needs ``IS NULL`` rather than ``= NULL`` for the
    global scope, so the comparison is built with :func:`sqlalchemy.sql.operators`
    equality which renders the right predicate on both dialects.

    Arguments:
        session: The active SQLAlchemy session.
        tool_name: The tool's registry name.
        scope: The scope being looked up.
        scope_id: The scope's target id, or None for the global scope.

    Returns:
        The matching row, or None.
    """
    stmt = select(ToolPolicyRow).where(
        ToolPolicyRow.tool_name == tool_name,
        ToolPolicyRow.scope == scope,
        ToolPolicyRow.scope_id.is_(scope_id)
        if scope_id is None
        else ToolPolicyRow.scope_id == scope_id,
    )
    return session.execute(stmt).scalar_one_or_none()  # type: ignore[attr-defined]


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
        memory_overrides=MemoryOverrides.from_dict(row.memory_overrides or {}),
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


def _to_tool_policy(row: ToolPolicyRow) -> ToolPolicy:
    """Map a tool policy row to its dataclass."""
    return ToolPolicy(
        tool_name=row.tool_name,
        scope=row.scope,  # type: ignore[arg-type]
        scope_id=row.scope_id,
        enabled=row.enabled,
        confirm=row.confirm,  # type: ignore[arg-type]
        updated_at=row.updated_at,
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


def build_store(db_url: str | None = None, *, require_existing: bool | None = None) -> ChatStore:
    """Select and build the process-wide ChatStore from a database URL.

    The literal URL ``memory`` yields an :class:`InMemoryChatStore` for throwaway
    runs and tests. A ``sqlite`` or ``postgresql`` URL yields a
    :class:`SqlChatStore` after applying the Alembic schema, so a fresh install
    and an upgraded one converge with no manual step. Any other scheme is a
    startup error (config-and-secrets spec section 8): the scheme is the only
    thing that chooses the engine, so an unrecognized one must fail loudly rather
    than surface as a late connection error. When ``db_url`` is None it is
    resolved from the environment (:func:`~orchestrator.db.resolve_database_url`).

    :func:`~orchestrator.db.run_migrations` runs a store-availability preflight
    (:func:`~orchestrator.db.preflight_store`) before it applies the schema. When
    fail-closed startup is armed and the store file is absent, the build raises
    rather than creating a fresh empty store on the boot disk (config-and-secrets.md
    section 8.1, epic #309).

    Arguments:
        db_url: A SQLAlchemy URL, the literal ``memory``, or None to resolve from
            the environment.
        require_existing: Whether an absent store location is a fatal error. None
            resolves it from ``SOTTO_STORE_REQUIRE_EXISTING`` (off by default), so a
            zero-config first run still creates the store.

    Returns:
        The selected, ready-to-use ChatStore.

    Raises:
        ValueError: If the URL scheme is neither ``sqlite`` nor ``postgresql``
            (nor the literal ``memory``).
        StoreUnavailableError: If fail-closed startup is armed and the store's
            location is absent (see :func:`~orchestrator.db.preflight_store`).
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
    run_migrations(sync_url, require_existing=require_existing)
    return SqlChatStore(sync_url)
