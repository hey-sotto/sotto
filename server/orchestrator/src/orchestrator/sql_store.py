# SPDX-License-Identifier: AGPL-3.0-only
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

Lock order. Every path that touches a project's notes, its chats' frozen notes
blocks, or deletes a chat locks the project row first (``SELECT ... FOR UPDATE``,
several projects in id order), and only then its chat and note rows. Clearing the
frozen blocks updates every chat row in a project, so without one order two such
paths deadlock on Postgres. The paths are ``replace_chat_notes``, ``add_note``,
``edit_note``, ``tombstone_note``, ``start_notes_session``, ``update_chat`` when it
changes ``shared`` or the project, ``delete_chat``, ``delete_chat_notes`` and
``delete_project``. Paths that write a single chat row and wait on nothing after it
(``record_turn``, a pin) need no project lock.

SQLite has no row locks, so there the order is moot, but the reads still have to
hold until the write: pysqlite opens a transaction only at the first write, so a
read before it runs outside any transaction and another connection can commit
right after it. Each of those paths therefore starts, on SQLite, with a write that
changes nothing (:func:`_hold_sqlite_write_lock`), which opens the transaction and
takes the database's write lock before anything is read.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

from sqlalchemy import (
    Column,
    Float,
    Select,
    Text,
    bindparam,
    case,
    cast,
    delete,
    false,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    type_coerce,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker, undefer

from orchestrator import crypto, key_rotation
from orchestrator.activity import local_served_item
from orchestrator.crypto import ENVELOPE_PREFIX
from orchestrator.db import make_engine, resolve_database_url, run_migrations, to_sync_url
from orchestrator.encrypted_types import EncryptedJSON, EncryptedText
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.models import Base
from orchestrator.models import Chat as ChatRow
from orchestrator.models import LocalTurn as LocalTurnRow
from orchestrator.models import Message as MessageRow
from orchestrator.models import PeerCaps as PeerCapsRow
from orchestrator.models import Project as ProjectRow
from orchestrator.models import ProjectNote as ProjectNoteRow
from orchestrator.models import StoreCanary as StoreCanaryRow
from orchestrator.models import ToolPolicy as ToolPolicyRow
from orchestrator.models import TurnToolCall as TurnToolCallRow
from orchestrator.project_notes import render_notes_block
from orchestrator.store import (
    LOCAL_TURN_REPLY_OFFSET_S,
    UNSET,
    Chat,
    ChatId,
    ChatOrigin,
    ChatStore,
    ConfirmPolicy,
    InMemoryChatStore,
    Message,
    NotesDrop,
    NotesSwap,
    Page,
    PeerCaps,
    Project,
    ProjectId,
    ProjectNote,
    ResolvedToolPolicy,
    StoreBusy,
    ToolPolicy,
    ToolScope,
    TurnReply,
    TurnToolCall,
    Unset,
    _check_note_chat,
    _check_notes_write,
    _check_origin,
    _feeds_notes,
    check_expected_notes,
    decode_cursor,
    drop_tombstoned,
    encode_cursor,
    note_text,
    notes_to_add,
    plan_chat_update,
    require_default_project_id,
    require_watermark_pair,
    resolve_enablement,
    split_policies,
    validate_tool_policy,
)

# Database backends the SqlChatStore supports, keyed by the URL scheme prefix.
# The scheme is authoritative (config-and-secrets spec section 8): ``sqlite``
# selects the native store, ``postgresql`` the container store, and anything else
# is a startup error rather than a late connection failure.
_SUPPORTED_SCHEMES = frozenset({"sqlite", "postgresql"})

# The canary table's single row id.
_CANARY_ID = 1

# How many of the newest sealed values to read from each sealed column, and how many of the
# oldest: a store that lived through a key change keeps its old-key rows at the old end.
_SAMPLES_PER_COLUMN = 8
_OLDEST_SAMPLES_PER_COLUMN = 4
# How many rows one chunk of the rotation rewrite holds in Python at a time.
_ROTATION_CHUNK = 500
# Candidate order for "newest": the first of these a sealed table has.
_RECENCY_COLUMNS = ("created_at", "seq", "updated_at")


def sealed_columns() -> list[Column]:
    """Return every column typed ``EncryptedText`` or ``EncryptedJSON``.

    Derived from the model metadata, so a sealed column added later is probed by the
    unlock proof without anyone remembering to list it (issue #372).

    Returns:
        The sealed columns, ordered by table then column.
    """
    return [
        column
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, EncryptedText | EncryptedJSON)
    ]


def _digest_value(digest: hashlib._Hash, key: tuple[object, ...], plaintext: str) -> None:
    """Fold one row's primary key and plaintext into a rotation digest."""
    body = plaintext.encode("utf-8")
    digest.update(repr(key).encode("utf-8") + b"\x00" + str(len(body)).encode() + b":" + body)


def _column_name(column: Column) -> str:
    """Return ``table.column``, the key rotation reports a sealed column under."""
    return f"{column.table.name}.{column.name}"


def _recency(column: Column) -> Column:
    """Return the column that orders a sealed column's table newest first."""
    table = column.table
    for name in _RECENCY_COLUMNS:
        if name in table.columns:
            return table.columns[name]
    return next(iter(table.primary_key.columns))


def _envelope_of(raw: str, *, is_json: bool) -> str | None:
    """Unwrap a raw stored value to a well-formed envelope, or None.

    Arguments:
        raw: The stored text (a JSON column holds the envelope as a quoted string).
        is_json: Whether the column is an ``EncryptedJSON`` one.

    Returns:
        The envelope when the value is one, else None.
    """
    value: object = raw
    if is_json:
        try:
            value = json.loads(raw)
        except ValueError:
            return None
    if isinstance(value, str) and crypto.is_well_formed_envelope(value):
        return value
    return None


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
        name: str | Unset = UNSET,
        instructions: str | None | Unset = UNSET,
        tool_overrides: dict[str, bool] | Unset = UNSET,
        memory_overrides: MemoryOverrides | Unset = UNSET,
    ) -> Project:
        """Update a project's mutable fields. See ChatStore.update_project."""
        with self._session_factory.begin() as session:
            row = session.get(ProjectRow, project_id)
            if row is None:
                raise KeyError(f"unknown project: {project_id}")
            if not isinstance(name, Unset):
                row.name = name
            if not isinstance(instructions, Unset):
                row.instructions = instructions
            if not isinstance(tool_overrides, Unset):
                _replace_project_overrides(session, project_id, tool_overrides)
            if not isinstance(memory_overrides, Unset):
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

        The project row is locked first and then its chat rows (on Postgres; on
        SQLite, which has no row locks, the database write lock is taken before
        anything is read), the module's lock order, so a note extraction in the
        project finishes before the cascade deletes its notes, instead of
        committing notes under the cascade, and no chat is created in the project
        between reading its chats and deleting them.
        """
        with self._session_factory.begin() as session:
            _hold_sqlite_write_lock(session)
            row = session.get(ProjectRow, project_id, with_for_update=True)
            if row is None:
                raise KeyError(f"unknown project: {project_id}")
            chat_ids = (
                session.execute(
                    select(ChatRow.id)
                    .where(ChatRow.project_id == project_id)
                    .order_by(ChatRow.id)
                    .with_for_update()
                )
                .scalars()
                .all()
            )
            # Notes first: they reference both the project and its chats.
            session.execute(delete(ProjectNoteRow).where(ProjectNoteRow.project_id == project_id))
            if chat_ids:
                session.execute(delete(ProjectNoteRow).where(ProjectNoteRow.chat_id.in_(chat_ids)))
                session.execute(delete(MessageRow).where(MessageRow.chat_id.in_(chat_ids)))
                session.execute(
                    delete(TurnToolCallRow).where(TurnToolCallRow.chat_id.in_(chat_ids))
                )
                session.execute(delete(LocalTurnRow).where(LocalTurnRow.chat_id.in_(chat_ids)))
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
        *,
        origin: ChatOrigin = "app",
        hidden: bool = False,
    ) -> Chat:
        """Create and persist a new chat. See ChatStore.create_chat.

        The project is checked before the insert without a lock, so a project
        deleted in between makes the insert meet the foreign key; that is reported
        as the unknown project it now is.
        """
        _check_origin(origin)
        chat = Chat(
            id=str(uuid.uuid4()),
            project_id=project_id,
            title=title,
            created_at=time.time(),
            origin=origin,
            hidden=hidden,
        )
        try:
            with self._session_factory.begin() as session:
                if project_id is not None and session.get(ProjectRow, project_id) is None:
                    raise KeyError(f"unknown project: {project_id}")
                session.add(
                    ChatRow(
                        id=chat.id,
                        project_id=chat.project_id,
                        title=chat.title,
                        created_at=chat.created_at,
                        origin=chat.origin,
                        hidden=chat.hidden,
                        pinned=chat.pinned,
                        shared=chat.shared,
                        last_activity_at=chat.last_activity_at,
                        user_turns=chat.user_turns,
                    )
                )
        except IntegrityError as exc:
            if project_id is not None and self.get_project(project_id) is None:
                raise KeyError(f"unknown project: {project_id}") from exc
            raise
        return chat

    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier. See ChatStore.get_chat.

        The one read that opens the chat's frozen notes block, a deferred column
        every other read leaves on disk.
        """
        with self._session_factory() as session:
            row = session.get(ChatRow, chat_id, options=[undefer(ChatRow.notes_block)])
            return _to_chat(row, with_notes_block=True) if row is not None else None

    def list_chats(
        self,
        project_id: ProjectId | None | Unset = UNSET,
        *,
        hidden: bool | Unset = UNSET,
        shared: bool | Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Chat]:
        """List chats, most recently active first. See ChatStore.list_chats."""
        stmt = select(ChatRow).order_by(ChatRow.last_activity_at.desc(), ChatRow.id.desc())
        if not isinstance(project_id, Unset):
            stmt = stmt.where(ChatRow.project_id == project_id)
        if not isinstance(hidden, Unset):
            stmt = stmt.where(ChatRow.hidden == hidden)
        if not isinstance(shared, Unset):
            stmt = stmt.where(ChatRow.shared == shared)
        stmt = _apply_cursor(stmt, ChatRow, cursor, descending=True, sort_attr="last_activity_at")
        with self._session_factory() as session:
            rows = session.execute(stmt.limit(limit + 1)).scalars().all()
        return _page([_to_chat(r) for r in rows], limit, sort_attr="last_activity_at")

    def update_chat(
        self,
        chat_id: ChatId,
        *,
        pinned: bool | Unset = UNSET,
        hidden: bool | Unset = UNSET,
        shared: bool | Unset = UNSET,
        project_id: ProjectId | None | Unset = UNSET,
        default_project_id: ProjectId | None | Unset = UNSET,
    ) -> Chat | None:
        """Change a chat's flags or move it. See ChatStore.update_chat.

        Every named field goes out in one ``UPDATE`` (an ORM attribute write would
        skip the fields that already match what this session read, which lets two
        concurrent updates interleave), and the chat is read back inside the same
        transaction, so the returned chat is exactly what this call committed. On
        Postgres the first read locks the row, so a concurrent move cannot slip in
        between the move check and the write. A change to ``shared`` or the project
        can remove notes and clear frozen blocks, so it first locks the chat's
        project and any target project (the module's lock order). The share check
        (``ChatNotInProject``) reads that locked row, so a move into the default
        project committed by another request first is always seen.
        """
        default_id = require_default_project_id(shared, default_project_id)
        with self._session_factory.begin() as session:
            if isinstance(shared, Unset) and isinstance(project_id, Unset):
                row = session.get(ChatRow, chat_id, with_for_update=True)
            else:
                target = project_id if isinstance(project_id, str) else None
                row = _lock_chat(session, chat_id, also=target)
            if row is None:
                return None
            if (
                not isinstance(project_id, Unset)
                and project_id is not None
                and session.get(ProjectRow, project_id) is None
            ):
                raise KeyError(f"unknown project: {project_id}")
            current = _to_chat(row)
            plan = plan_chat_update(
                current,
                pinned,
                hidden,
                shared,
                project_id,
                has_live_notes=lambda: _has_live_notes(session, chat_id),
                default_project_id=default_id,
            )
            if plan.drop is not None:
                _delete_notes_of(session, chat_id, plan.drop)
            if plan.clear_blocks and current.project_id is not None:
                _clear_frozen_blocks(session, current.project_id)
            if plan.values:
                session.execute(
                    update(ChatRow)
                    .where(ChatRow.id == chat_id)
                    .values(**plan.values)
                    .execution_options(synchronize_session=False)
                )
                session.refresh(row)
            return _to_chat(row)

    def record_turn(
        self,
        chat_id: ChatId,
        *,
        at: float,
        promote_if_app_turn: bool,
        promote_after_user_turns: int,
    ) -> Chat:
        """Count a user turn on a chat. See ChatStore.record_turn.

        The count, the activity time and the promotion are computed in the
        ``UPDATE`` itself (the right-hand side reads the row's values before the
        write), so two turns recorded at once both count.
        """
        at_value = literal(at, Float)
        hidden = (
            false()
            if promote_if_app_turn
            else case(
                (ChatRow.user_turns + 1 >= promote_after_user_turns, false()),
                else_=ChatRow.hidden,
            )
        )
        with self._session_factory.begin() as session:
            result = session.execute(
                update(ChatRow)
                .where(ChatRow.id == chat_id)
                .values(
                    user_turns=ChatRow.user_turns + 1,
                    last_activity_at=case(
                        (ChatRow.last_activity_at < at_value, at_value),
                        else_=ChatRow.last_activity_at,
                    ),
                    hidden=hidden,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise KeyError(f"unknown chat: {chat_id}")
            row = session.get(ChatRow, chat_id)
            return _to_chat(row)

    def start_notes_session(self, chat_id: ChatId, *, at: float) -> str | None:
        """Render and freeze a chat's notes block. See ChatStore.start_notes_session.

        Locks the chat's project, then the chat, the module's lock order, so the
        notes read here are the ones still live when the block is frozen.
        """
        with self._session_factory.begin() as session:
            chat = _lock_chat(session, chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            block = None
            if chat.project_id is not None:
                rows = (
                    session.execute(
                        select(ProjectNoteRow).where(
                            ProjectNoteRow.project_id == chat.project_id,
                            ProjectNoteRow.deleted == false(),
                        )
                    )
                    .scalars()
                    .all()
                )
                block = render_notes_block(_to_note(r) for r in rows)
            session.execute(
                update(ChatRow)
                .where(ChatRow.id == chat_id)
                .values(notes_block=block, notes_session_at=at)
                .execution_options(synchronize_session=False)
            )
            return block

    def delete_chat(self, chat_id: ChatId) -> None:
        """Delete a chat and everything scoped to it. See ChatStore.delete_chat.

        The notes, messages and chat-scoped tool policies are removed in
        Python-driven statements rather than relying on a database cascade, so the
        behavior is identical on SQLite and Postgres. The chat's project and then
        the chat row are locked first (on Postgres, the module's lock order), so a
        note extraction in the project finishes before the notes are deleted,
        instead of committing notes under the delete.
        """
        with self._session_factory.begin() as session:
            chat = _lock_chat(session, chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if _feeds_notes(_to_chat(chat), lambda: _has_live_notes(session, chat_id)):
                _drop_chat_notes(session, chat_id, chat.project_id, "all")
            else:
                _delete_notes_of(session, chat_id, "all")
            session.execute(delete(MessageRow).where(MessageRow.chat_id == chat_id))
            session.execute(delete(TurnToolCallRow).where(TurnToolCallRow.chat_id == chat_id))
            session.execute(delete(LocalTurnRow).where(LocalTurnRow.chat_id == chat_id))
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

    def append_message(
        self, chat_id: ChatId, message: Message, *, created_at: float | None = None
    ) -> Message:
        """Append a message to a chat. See ChatStore.append_message."""
        with self._session_factory.begin() as session:
            if session.get(ChatRow, chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if not message.id:
                message.id = str(uuid.uuid4())
            message.chat_id = chat_id
            if created_at is not None:
                message.created_at = created_at
            session.add(
                MessageRow(
                    id=message.id,
                    chat_id=message.chat_id,
                    role=message.role,
                    content=message.content,
                    created_at=message.created_at,
                    turn_id=message.turn_id,
                    finish_reason=message.finish_reason,
                    **_activity_kwargs(message.activity),
                )
            )
        return message

    def append_turn_message(self, chat_id: ChatId, message: Message) -> tuple[Message, bool]:
        """Append a keyed user message once. See ChatStore.append_turn_message.

        On SQLite the write lock is taken before the existence read, so a second
        writer waits and then finds the row. On Postgres the unique index decides:
        the insert runs in a savepoint, and a loser's violation is caught and
        answered with the winner's row.
        """
        turn_id = message.turn_id
        if turn_id is None:
            raise ValueError("a turn message needs a turn_id")
        with self._session_factory.begin() as session:
            _hold_sqlite_write_lock(session)
            if session.get(ChatRow, chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}")
            existing = _keyed_message(session, chat_id, turn_id)
            if existing is not None:
                return _to_message(existing), False
            if not message.id:
                message.id = str(uuid.uuid4())
            message.chat_id = chat_id
            try:
                with session.begin_nested():
                    session.add(
                        MessageRow(
                            id=message.id,
                            chat_id=chat_id,
                            role=message.role,
                            content=message.content,
                            created_at=message.created_at,
                            turn_id=turn_id,
                            finish_reason=message.finish_reason,
                            **_activity_kwargs(message.activity),
                        )
                    )
            except IntegrityError:
                winner = _keyed_message(session, chat_id, turn_id)
                if winner is None:
                    raise
                return _to_message(winner), False
        return message, True

    def record_local_turn(
        self,
        chat_id: ChatId,
        peer_id: str,
        turn_id: str,
        user_text: str,
        assistant_text: str,
        *,
        occurred_at: float,
    ) -> bool:
        """Store a phone-reported exchange once. See ChatStore.record_local_turn.

        On SQLite the write lock is taken before the ledger read, so a second writer
        waits and then finds the row. On Postgres the primary key decides: the ledger
        insert runs in a savepoint and a loser's violation answers False, with no
        message written (the claim comes first, in the same transaction).
        """
        with self._session_factory.begin() as session:
            _hold_sqlite_write_lock(session)
            if session.get(ChatRow, chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if session.get(LocalTurnRow, (peer_id, turn_id)) is not None:
                return False
            try:
                with session.begin_nested():
                    session.add(
                        LocalTurnRow(
                            peer_id=peer_id,
                            turn_id=turn_id,
                            chat_id=chat_id,
                            created_at=time.time(),
                        )
                    )
            except IntegrityError as exc:
                if session.get(LocalTurnRow, (peer_id, turn_id)) is None:
                    # No ledger row won, so the key failed: the chat was deleted after
                    # the check above (Postgres holds no write lock to prevent it).
                    chat_gone = session.scalar(select(ChatRow.id).where(ChatRow.id == chat_id))
                    if chat_gone is None:
                        raise KeyError(f"unknown chat: {chat_id}") from exc
                    raise
                return False
            for role, content, at in (
                ("user", user_text, occurred_at),
                ("assistant", assistant_text, occurred_at + LOCAL_TURN_REPLY_OFFSET_S),
            ):
                session.add(
                    MessageRow(
                        id=str(uuid.uuid4()),
                        chat_id=chat_id,
                        role=role,
                        content=content,
                        created_at=at,
                        **_activity_kwargs([local_served_item()] if role == "assistant" else None),
                    )
                )
            session.execute(
                update(ChatRow)
                .where(ChatRow.id == chat_id, ChatRow.last_activity_at < occurred_at)
                .values(last_activity_at=occurred_at)
                .execution_options(synchronize_session=False)
            )
            return True

    def get_local_turn_chat(self, peer_id: str, turn_id: str) -> ChatId | None:
        """Return the chat a phone-reported turn landed in. See ChatStore."""
        with self._session_factory() as session:
            row = session.get(LocalTurnRow, (peer_id, turn_id))
            return None if row is None else row.chat_id

    def get_turn_reply(self, chat_id: ChatId, turn_id: str) -> TurnReply | None:
        """Return the stored reply of a keyed turn. See ChatStore.get_turn_reply."""
        with self._session_factory() as session:
            keyed = _keyed_message(session, chat_id, turn_id)
            if keyed is None:
                return None
            following = session.execute(
                select(MessageRow)
                .where(
                    MessageRow.chat_id == chat_id,
                    tuple_(MessageRow.created_at, MessageRow.id) > (keyed.created_at, keyed.id),
                )
                .order_by(MessageRow.created_at.asc(), MessageRow.id.asc())
                .limit(1)
            ).scalar_one_or_none()
            if following is None or following.role != "assistant":
                return None
            return TurnReply(following.content, following.finish_reason, following.activity)

    def list_turn_tool_calls(self, chat_id: ChatId, turn_id: str) -> dict[int, TurnToolCall]:
        """Return a keyed turn's recorded calls. See ChatStore.list_turn_tool_calls."""
        with self._session_factory() as session:
            rows = session.execute(
                select(TurnToolCallRow).where(
                    TurnToolCallRow.chat_id == chat_id, TurnToolCallRow.turn_id == turn_id
                )
            ).scalars()
            return {row.call_index: _to_turn_tool_call(row) for row in rows}

    def get_turn_tool_call(self, chat_id: ChatId, turn_id: str, index: int) -> TurnToolCall | None:
        """Return a recorded tool call. See ChatStore.get_turn_tool_call."""
        with self._session_factory() as session:
            row = session.get(TurnToolCallRow, (chat_id, turn_id, index))
            return None if row is None else _to_turn_tool_call(row)

    def put_turn_tool_call(
        self, chat_id: ChatId, turn_id: str, index: int, record: TurnToolCall
    ) -> None:
        """Record a tool call. See ChatStore.put_turn_tool_call."""
        outcome = _turn_tool_call_outcome(record)
        with self._session_factory.begin() as session:
            _hold_sqlite_write_lock(session)
            if session.get(ChatRow, chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}")
            row = session.get(TurnToolCallRow, (chat_id, turn_id, index))
            if row is None:
                session.add(
                    TurnToolCallRow(
                        chat_id=chat_id,
                        turn_id=turn_id,
                        call_index=index,
                        outcome=outcome,
                        created_at=time.time(),
                    )
                )
            else:
                row.outcome = outcome

    def list_messages(
        self,
        chat_id: ChatId,
        limit: int = 50,
        cursor: str | None = None,
        *,
        after: float | None = None,
    ) -> Page[Message]:
        """List a chat's messages chronologically. See ChatStore.list_messages."""
        stmt = (
            select(MessageRow)
            .where(MessageRow.chat_id == chat_id)
            .order_by(MessageRow.created_at.asc(), MessageRow.id.asc())
        )
        if after is not None:
            # A plain float column, so the bound is compared in SQL and the
            # messages before it are never loaded or decrypted.
            stmt = stmt.where(MessageRow.created_at > after)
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

    # --- Project notes -----------------------------------------------------

    def add_note(self, project_id: ProjectId, chat_id: ChatId | None, content: str) -> ProjectNote:
        """Add a note to a project. See ChatStore.add_note.

        Locks the project row first, the module's lock order.
        """
        text = note_text(content)
        with self._session_factory.begin() as session:
            _lock_projects(session, [project_id])
            if session.get(ProjectRow, project_id) is None:
                raise KeyError(f"unknown project: {project_id}")
            if chat_id is not None:
                chat = session.get(ChatRow, chat_id)
                if chat is None:
                    raise KeyError(f"unknown chat: {chat_id}")
                # The project lock holds off a move into or out of it, so this
                # check stands until the insert commits.
                _check_note_chat(_to_chat(chat), project_id)
            return _insert_note(session, project_id, chat_id, text)

    def list_notes(
        self, project_id: ProjectId, *, include_deleted: bool = False
    ) -> list[ProjectNote]:
        """List a project's notes, oldest first. See ChatStore.list_notes."""
        stmt = (
            select(ProjectNoteRow)
            .where(ProjectNoteRow.project_id == project_id)
            .order_by(ProjectNoteRow.created_at.asc(), ProjectNoteRow.id.asc())
        )
        if not include_deleted:
            stmt = stmt.where(ProjectNoteRow.deleted == false())
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
        return [_to_note(r) for r in rows]

    def get_note(self, note_id: str) -> ProjectNote | None:
        """Read one note by id. See ChatStore.get_note."""
        with self._session_factory() as session:
            row = session.get(ProjectNoteRow, note_id)
            return _to_note(row) if row is not None else None

    def edit_note(self, note_id: str, content: str) -> ProjectNote | None:
        """Replace a note's text as the owner. See ChatStore.edit_note.

        Locks the note's project, then the note, the module's lock order.
        """
        text = note_text(content)
        with self._session_factory.begin() as session:
            row = _lock_note(session, note_id)
            if row is None or row.deleted:
                return None
            row.content = text
            row.owner_edited = True
            row.updated_at = max(row.updated_at, time.time())
            _clear_frozen_blocks(session, row.project_id)
            return _to_note(row)

    def tombstone_note(self, note_id: str) -> bool:
        """Delete a note, keeping a tombstone. See ChatStore.tombstone_note.

        Locks the note's project, then the note, the module's lock order.
        """
        with self._session_factory.begin() as session:
            row = _lock_note(session, note_id)
            if row is None or row.deleted:
                return False
            row.deleted = True
            row.updated_at = max(row.updated_at, time.time())
            _clear_frozen_blocks(session, row.project_id)
            return True

    def replace_chat_notes(
        self,
        chat_id: ChatId,
        keep_ids: set[str],
        add: list[str],
        *,
        expected_project_id: ProjectId,
        expected_watermark: float | None | Unset = UNSET,
        watermark: float | Unset = UNSET,
        retire_ids: Iterable[str] = (),
        expected_note_ids: set[str] | None = None,
    ) -> NotesSwap:
        """Swap a chat's extracted notes. See ChatStore.replace_chat_notes.

        The expected project and then the chat row are locked (on Postgres, the
        module's lock order; on SQLite, the database write lock is taken first) in
        the writing transaction, so the shared, project and watermark checks hold
        at the write. Should the notes' foreign key still refuse the insert, that
        is reported as the chat being gone. Only ids
        and flags are compared in SQL, never the sealed note text: the project's
        tombstones are opened here, in the locked transaction, to refuse an add
        that would write a deleted note back, and only when there is something to
        add. A retired note's chat is checked in the same locked transaction: the
        project lock holds off a change to its sharing or its project, since
        ``update_chat`` takes that lock to change either.
        """
        require_watermark_pair(expected_watermark, watermark)
        candidates = notes_to_add(add)
        retire = sorted(set(retire_ids))
        try:
            with self._session_factory.begin() as session:
                _lock_projects(session, [expected_project_id])
                chat = session.get(ChatRow, chat_id, with_for_update=True)
                if chat is None:
                    raise KeyError(f"unknown chat: {chat_id}")
                _check_notes_write(_to_chat(chat), expected_project_id, expected_watermark)
                if expected_note_ids is not None:
                    own = session.execute(
                        select(ProjectNoteRow.id).where(
                            ProjectNoteRow.chat_id == chat_id,
                            ProjectNoteRow.owner_edited == false(),
                            ProjectNoteRow.deleted == false(),
                        )
                    )
                    check_expected_notes(chat_id, set(own.scalars().all()), expected_note_ids)
                retired: Sequence[str] = []
                if retire:
                    retired = (
                        session.execute(
                            select(ProjectNoteRow.id)
                            .join(ChatRow, ChatRow.id == ProjectNoteRow.chat_id)
                            .where(
                                ProjectNoteRow.id.in_(retire),
                                ProjectNoteRow.project_id == expected_project_id,
                                ProjectNoteRow.owner_edited == false(),
                                ProjectNoteRow.deleted == false(),
                                ChatRow.shared == true(),
                                ChatRow.project_id == expected_project_id,
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if retired:
                        session.execute(
                            delete(ProjectNoteRow).where(ProjectNoteRow.id.in_(list(retired)))
                        )
                session.execute(
                    delete(ProjectNoteRow).where(
                        ProjectNoteRow.chat_id == chat_id,
                        ProjectNoteRow.owner_edited == false(),
                        ProjectNoteRow.deleted == false(),
                        ProjectNoteRow.id.not_in(list(keep_ids)),
                    )
                )
                if not isinstance(watermark, Unset):
                    session.execute(
                        update(ChatRow)
                        .where(ChatRow.id == chat_id)
                        .values(notes_watermark=watermark)
                        .execution_options(synchronize_session=False)
                    )
                tombstones = (
                    session.execute(
                        select(ProjectNoteRow.content).where(
                            ProjectNoteRow.project_id == expected_project_id,
                            ProjectNoteRow.deleted == true(),
                        )
                    )
                    .scalars()
                    .all()
                    if candidates
                    else []
                )
                added = [
                    _insert_note(session, expected_project_id, chat_id, content)
                    for content in drop_tombstoned(candidates, tombstones)
                ]
        except IntegrityError as exc:
            if self.get_chat(chat_id) is None:
                raise KeyError(f"unknown chat: {chat_id}") from exc
            raise
        return NotesSwap(added, retired)

    def delete_chat_notes(self, chat_id: ChatId) -> None:
        """Remove a chat's live notes and reset its watermark. See ChatStore.delete_chat_notes.

        Locks the chat's project, then the chat, the module's lock order. The
        chat's tombstones stay.
        """
        with self._session_factory.begin() as session:
            chat = _lock_chat(session, chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if _feeds_notes(_to_chat(chat), lambda: _has_live_notes(session, chat_id)):
                _drop_chat_notes(session, chat_id, chat.project_id, "live")
            else:
                _delete_notes_of(session, chat_id, "live")
            session.execute(
                update(ChatRow)
                .where(ChatRow.id == chat_id)
                .values(notes_watermark=None)
                .execution_options(synchronize_session=False)
            )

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

    # --- Store key canary (issue #372) -------------------------------------

    def save_peer_caps(self, peer_id: str, caps: PeerCaps) -> None:
        """Upsert the peer's report. See ChatStore.save_peer_caps."""
        value = {
            "granted": list(caps.granted),
            "requestable": list(caps.requestable),
            "shizuku": caps.shizuku,
        }
        with self._session_factory() as session, session.begin():
            _hold_sqlite_write_lock(session)
            row = session.get(PeerCapsRow, peer_id)
            if row is None:
                session.add(PeerCapsRow(peer_id=peer_id, caps=value, updated_at=time.time()))
            else:
                row.caps = value
                row.updated_at = time.time()

    def load_peer_caps(self) -> dict[str, PeerCaps]:
        """Read every saved report. See ChatStore.load_peer_caps."""
        with self._session_factory() as session:
            rows = session.execute(select(PeerCapsRow)).scalars().all()
            return {
                row.peer_id: PeerCaps(
                    granted=[str(k) for k in row.caps.get("granted", [])],
                    requestable=[str(k) for k in row.caps.get("requestable", [])],
                    shizuku=bool(row.caps.get("shizuku")),
                )
                for row in rows
            }

    def read_canary(self) -> str | None:
        """Read the canary envelope. See ChatStore.read_canary."""
        with self._session_factory() as session:
            return session.execute(
                select(StoreCanaryRow.envelope).where(StoreCanaryRow.id == _CANARY_ID)
            ).scalar_one_or_none()

    def write_canary(self, envelope: str) -> bool:
        """Insert the canary if absent. See ChatStore.write_canary."""
        with self._session_factory() as session:
            try:
                session.add(
                    StoreCanaryRow(id=_CANARY_ID, envelope=envelope, created_at=time.time())
                )
                session.commit()
            except IntegrityError:
                session.rollback()
                return False
            return True

    def replace_canary(self, envelope: str) -> None:
        """Overwrite the canary. See ChatStore.replace_canary."""
        with self._session_factory() as session, session.begin():
            row = session.get(StoreCanaryRow, _CANARY_ID)
            if row is None:
                session.add(
                    StoreCanaryRow(id=_CANARY_ID, envelope=envelope, created_at=time.time())
                )
            else:
                row.envelope = envelope
                row.created_at = time.time()

    def replace_canary_if(self, expected: str, envelope: str) -> bool:
        """Swap the canary if it still matches. See ChatStore.replace_canary_if.

        One ``UPDATE ... WHERE id = 1 AND envelope = :expected``, so the database
        decides the race on both dialects; the rowcount says whether this call won.
        """
        with self._session_factory() as session, session.begin():
            result = session.execute(
                update(StoreCanaryRow)
                .where(StoreCanaryRow.id == _CANARY_ID, StoreCanaryRow.envelope == expected)
                .values(envelope=envelope, created_at=time.time())
            )
            return result.rowcount == 1

    def sealed_samples(self) -> list[str]:
        """Return raw sealed values from every sealed column. See ChatStore.sealed_samples.

        Per column: the newest ``_SAMPLES_PER_COLUMN`` and the oldest
        ``_OLDEST_SAMPLES_PER_COLUMN`` (two bounded ordered queries), de-duplicated.

        The column is cast to ``Text`` so nothing is decrypted (or fails) on the way. The
        prefix filter is a ``substr`` compare, which is case-sensitive on SQLite and
        Postgres (``LIKE`` is not on SQLite); a JSON column stores the envelope as a
        quoted string, so its prefix starts with a double quote. The candidates are then
        checked in Python, so a lookalike row is dropped.
        """
        samples: list[str] = []
        with self._session_factory() as session:
            for column in sealed_columns():
                is_json = isinstance(column.type, EncryptedJSON)
                prefix = ('"' if is_json else "") + ENVELOPE_PREFIX
                raw = cast(column, Text)
                recency = _recency(column)
                seen: set[str] = set()
                for order, limit in (
                    (recency.desc(), _SAMPLES_PER_COLUMN),
                    (recency.asc(), _OLDEST_SAMPLES_PER_COLUMN),
                ):
                    rows = session.execute(
                        select(raw)
                        .where(func.substr(raw, 1, len(prefix)) == prefix)
                        .order_by(order)
                        .limit(limit)
                    ).scalars()
                    for value in rows:
                        envelope = _envelope_of(value, is_json=is_json)
                        if envelope is not None and envelope not in seen:
                            seen.add(envelope)
                            samples.append(envelope)
        return samples

    # --- Key rotation (issue #468) -----------------------------------------

    def database_file(self) -> Path | None:
        """Return the SQLite file path, or None for another dialect or an in-memory file."""
        if self._engine.dialect.name != "sqlite":
            return None
        database = self._engine.url.database
        if not database or database == ":memory:":
            return None
        return Path(database)

    def snapshot_to(self, dest: Path) -> None:
        """Write a consistent copy with ``VACUUM INTO``. See ChatStore.snapshot_to."""
        if self._engine.dialect.name != "sqlite":
            raise NotImplementedError("only SQLite stores have a file to copy")
        # VACUUM cannot run inside a transaction, so take a connection with none.
        with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM INTO ?", (str(dest),))

    def _count_sealed(self, session: Session, column: Column) -> int:
        """Count the non-null values of a sealed column (rotation's before/after check)."""
        return session.execute(
            select(func.count()).select_from(column.table).where(column.is_not(None))
        ).scalar_one()

    def rotate_sealed(
        self,
        old_key: bytes,
        new_key: bytes,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> dict[str, int]:
        """Re-encrypt every sealed column in one transaction. See ChatStore.rotate_sealed.

        Reads and writes the stored text directly (``cast`` to ``Text`` and an explicit
        bind type), so the column types never decrypt or encrypt a second time and the
        process key is not involved. The write lock is taken before the first read on
        SQLite. Counts are taken first, each column is rewritten in keyset chunks, then
        every rewritten value is opened under ``new_key`` and the counts and the canary
        are checked before ``before_commit`` runs and the transaction commits.
        """
        columns = sealed_columns()
        names = [_column_name(column) for column in columns]
        pairs = list(zip(names, columns, strict=True))
        with self._session_factory() as session, session.begin():
            _hold_sqlite_write_lock(session)
            before = {name: self._count_sealed(session, column) for name, column in pairs}
            results = {
                name: self._rewrite_column(session, column, old_key, new_key)
                for name, column in pairs
            }
            rewritten = {name: count for name, (count, _digest) in results.items()}
            canary = key_rotation.reseal_canary(self._canary_in(session), old_key, new_key)
            if session.get(StoreCanaryRow, _CANARY_ID) is None:
                session.add(StoreCanaryRow(id=_CANARY_ID, envelope=canary, created_at=time.time()))
            else:
                session.execute(
                    update(StoreCanaryRow)
                    .where(StoreCanaryRow.id == _CANARY_ID)
                    .values(envelope=canary, created_at=time.time())
                    .execution_options(synchronize_session=False)
                )
            session.flush()
            for name, column in pairs:
                opened, digest = self._plaintext_digest(session, column, new_key)
                if opened != rewritten[name]:
                    raise key_rotation.RotationFailedError(
                        f"{name}: {opened} values open under the new key, "
                        f"expected {rewritten[name]}"
                    )
                if digest != results[name][1]:
                    raise key_rotation.RotationFailedError(
                        f"{name}: the plaintexts differ from before the rewrite"
                    )
                if self._count_sealed(session, column) != before[name]:
                    raise key_rotation.RotationFailedError(f"{name}: the row count changed")
            key_rotation.check_canary(self._canary_in(session), new_key)
            if before_commit is not None:
                before_commit()
        return rewritten

    @staticmethod
    def _canary_in(session: Session) -> str | None:
        """Read the canary text inside an open rotation session."""
        return session.execute(
            select(StoreCanaryRow.envelope).where(StoreCanaryRow.id == _CANARY_ID)
        ).scalar_one_or_none()

    def _iter_sealed(
        self, session: Session, column: Column
    ) -> Iterator[tuple[tuple[object, ...], str]]:
        """Yield ``(primary key, envelope)`` for each well-formed envelope in a column.

        Keyset-paged by primary key, ``_ROTATION_CHUNK`` rows at a time, so a large table
        never sits in one Python list.

        Arguments:
            session: The open rotation session.
            column: The sealed column.
        """
        is_json = isinstance(column.type, EncryptedJSON)
        prefix = ('"' if is_json else "") + ENVELOPE_PREFIX
        pk = list(column.table.primary_key.columns)
        raw = cast(column, Text)
        last: tuple[object, ...] | None = None
        while True:
            stmt = (
                select(*pk, raw)
                .where(func.substr(raw, 1, len(prefix)) == prefix)
                .order_by(*pk)
                .limit(_ROTATION_CHUNK)
            )
            if last is not None:
                stmt = stmt.where(tuple_(*pk) > tuple_(*last))
            rows = session.execute(stmt).all()
            for row in rows:
                envelope = _envelope_of(row[-1], is_json=is_json)
                if envelope is None:
                    continue
                yield tuple(row[:-1]), envelope
            if len(rows) < _ROTATION_CHUNK:
                return
            last = tuple(rows[-1][:-1])

    def _rewrite_column(
        self, session: Session, column: Column, old_key: bytes, new_key: bytes
    ) -> tuple[int, str]:
        """Reseal one column's envelopes chunk by chunk; return how many and a digest.

        The digest covers every plaintext with its primary key, in key order, so the
        verification can prove the same plaintext sits under the same row afterwards.

        The update binds the sealed text with the column's underlying type
        (``column.type.impl``), so a JSON column stores the quoted envelope exactly as a
        normal write does and the encrypting column type never runs over it.

        Raises:
            RotationFailedError: When an envelope does not open under ``old_key`` (it was
                sealed under a third key, which a rotation cannot carry over).
        """
        pk = list(column.table.primary_key.columns)
        stmt = (
            update(column.table)
            .where(*(c == bindparam(f"pk_{c.key}") for c in pk))
            .values({column.key: bindparam("sealed", type_=column.type.impl)})
            .execution_options(synchronize_session=False)
        )
        total = 0
        digest = hashlib.sha256()
        batch: list[dict[str, object]] = []
        for key, envelope in self._iter_sealed(session, column):
            try:
                plaintext = crypto.decrypt_with_key(old_key, envelope)
            except crypto.DecryptError as exc:
                raise key_rotation.RotationFailedError(
                    f"{_column_name(column)}: a value does not open under the old key"
                ) from exc
            _digest_value(digest, key, plaintext)
            sealed = crypto.encrypt_with_key(new_key, plaintext)
            batch.append(
                {**{f"pk_{c.key}": v for c, v in zip(pk, key, strict=True)}, "sealed": sealed}
            )
            total += 1
            if len(batch) >= _ROTATION_CHUNK:
                session.execute(stmt, batch)
                batch = []
        if batch:
            session.execute(stmt, batch)
        return total, digest.hexdigest()

    def _plaintext_digest(self, session: Session, column: Column, key: bytes) -> tuple[int, str]:
        """Open every envelope of a column under ``key``; return the count and digest.

        Raises:
            RotationFailedError: When a value does not open under ``key``.
        """
        total = 0
        digest = hashlib.sha256()
        for row_key, envelope in self._iter_sealed(session, column):
            try:
                plaintext = crypto.decrypt_with_key(key, envelope)
            except crypto.DecryptError as exc:
                raise key_rotation.RotationFailedError(
                    f"{_column_name(column)}: a value does not open under the new key"
                ) from exc
            _digest_value(digest, row_key, plaintext)
            total += 1
        return total, digest.hexdigest()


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


def _apply_cursor(
    stmt: Select,
    row_type: type,
    cursor: str | None,
    *,
    descending: bool,
    sort_attr: str = "created_at",
) -> Select:
    """Add a keyset ``WHERE`` to a statement from an opaque cursor.

    The cursor encodes the previous page's last ``(timestamp, id)``. A row-value
    comparison selects rows strictly after it in the statement's order, which is
    portable across SQLite and Postgres.

    Arguments:
        stmt: The base select, already ordered.
        row_type: The mapped row class being queried.
        cursor: The opaque cursor, or None for the first page.
        descending: Whether the ordering is descending.
        sort_attr: The timestamp column the statement sorts by, ``created_at``
            unless the listing sorts by another (chats use ``last_activity_at``).

    Returns:
        The statement with the cursor predicate applied.
    """
    if cursor is None:
        return stmt
    sort_at, item_id = decode_cursor(cursor)
    key = tuple_(getattr(row_type, sort_attr), row_type.id)
    bound = tuple_(sort_at, item_id)
    return stmt.where(key < bound if descending else key > bound)


def _page[T](rows: list[T], limit: int, *, sort_attr: str = "created_at") -> Page[T]:
    """Trim an over-fetched row list to a page and mint the next cursor.

    The query fetches ``limit + 1`` rows; the extra row, if present, signals more
    pages and is dropped from the returned page.

    Arguments:
        rows: Up to ``limit + 1`` ordered result objects.
        limit: The requested page size.
        sort_attr: The timestamp attribute the listing sorts by, matching the one
            given to :func:`_apply_cursor`.

    Returns:
        A page of at most ``limit`` rows, with a next_cursor when more remain.
    """
    has_more = len(rows) > limit
    window = rows[:limit]
    next_cursor = None
    if has_more and window:
        last = window[-1]
        next_cursor = encode_cursor(getattr(last, sort_attr), last.id)  # type: ignore[attr-defined]
    return Page(items=window, next_cursor=next_cursor)


# How many times :func:`_lock_chat` re-reads a chat that moved to another project
# between learning its project and locking it. A move needs both project locks, so
# a second attempt only fails if yet another move commits in that window.
_LOCK_ATTEMPTS = 5


def _hold_sqlite_write_lock(session: Session) -> None:
    """On SQLite, open the transaction and take the write lock before any read.

    pysqlite issues ``BEGIN`` only before a write, so the reads a locked path
    checks (the chat is shared, it is in this project) would otherwise run outside
    the transaction, and a move or an unshare another connection commits between
    such a read and the write would be overruled. An ``UPDATE`` that matches no row
    still opens the transaction and takes SQLite's write lock, so no other writer
    commits until this transaction ends. Postgres locks rows instead, so there this
    does nothing.

    Arguments:
        session: The open transactional session, before its first read.
    """
    if session.get_bind().dialect.name == "sqlite":
        session.execute(
            update(ProjectRow)
            .where(false())
            .values(name=ProjectRow.name)
            .execution_options(synchronize_session=False)
        )


def _lock_projects(session: Session, project_ids: Iterable[ProjectId | None]) -> None:
    """Lock project rows in id order, the first step of the module's lock order.

    A missing project locks nothing. On SQLite, which drops ``FOR UPDATE``, it
    takes the database write lock instead (:func:`_hold_sqlite_write_lock`).

    Arguments:
        session: The open transactional session.
        project_ids: The projects to lock; None entries are ignored.
    """
    _hold_sqlite_write_lock(session)
    wanted = sorted({project_id for project_id in project_ids if project_id is not None})
    if wanted:
        session.execute(
            select(ProjectRow.id)
            .where(ProjectRow.id.in_(wanted))
            .order_by(ProjectRow.id)
            .with_for_update()
        ).all()


def _lock_chat(
    session: Session, chat_id: ChatId, *, also: ProjectId | None = None
) -> ChatRow | None:
    """Lock a chat's project (and ``also``), then the chat row, in that order.

    The chat's project is read without a lock first, since it is needed to take
    the project lock. If the chat moved before its row was locked, the project
    locks just taken are the wrong ones: on Postgres they are released by rolling
    back to a savepoint and the read starts again. On SQLite the database write
    lock is taken before that first read (:func:`_hold_sqlite_write_lock`), so the
    chat cannot move under it.

    Arguments:
        session: The open transactional session.
        chat_id: The chat to lock.
        also: Another project to lock in the same ordered step (a move target).

    Returns:
        The locked chat row, or None when the chat does not exist.

    Raises:
        StoreBusy: If the chat moved on every attempt.
    """
    _hold_sqlite_write_lock(session)
    use_savepoint = session.get_bind().dialect.name == "postgresql"
    for _ in range(_LOCK_ATTEMPTS):
        found = session.execute(select(ChatRow.project_id).where(ChatRow.id == chat_id)).first()
        if found is None:
            return None
        project_id = found[0]
        savepoint = session.begin_nested() if use_savepoint else None
        _lock_projects(session, (project_id, also))
        row = session.get(ChatRow, chat_id, with_for_update=True, populate_existing=True)
        if row is None or row.project_id == project_id:
            if savepoint is not None:
                savepoint.commit()
            return row
        if savepoint is not None:
            savepoint.rollback()
    raise StoreBusy(f"chat {chat_id} kept moving while it was being locked")


def _lock_note(session: Session, note_id: str) -> ProjectNoteRow | None:
    """Lock a note's project, then the note row, in that order.

    A note never changes project, so its project can be read without a lock and
    needs no re-check.

    Arguments:
        session: The open transactional session.
        note_id: The note to lock.

    Returns:
        The locked note row, or None when the note does not exist.
    """
    found = session.execute(
        select(ProjectNoteRow.project_id).where(ProjectNoteRow.id == note_id)
    ).first()
    if found is None:
        return None
    _lock_projects(session, [found[0]])
    return session.get(ProjectNoteRow, note_id, with_for_update=True, populate_existing=True)


def _has_live_notes(session: Session, chat_id: ChatId) -> bool:
    """Whether a chat has any note that is not a tombstone, read in the session.

    Arguments:
        session: The open transactional session.
        chat_id: Identifier of the chat.

    Returns:
        True when at least one live note names the chat.
    """
    stmt = (
        select(ProjectNoteRow.id)
        .where(ProjectNoteRow.chat_id == chat_id, ProjectNoteRow.deleted == false())
        .limit(1)
    )
    return session.execute(stmt).first() is not None


def _clear_frozen_blocks(session: Session, project_id: ProjectId) -> None:
    """Clear the frozen notes block and session of every chat in a project.

    Arguments:
        session: The open transactional session.
        project_id: The project whose chats re-read the notes on their next turn.
    """
    session.execute(
        update(ChatRow)
        .where(ChatRow.project_id == project_id)
        .values(notes_block=None, notes_session_at=None)
        .execution_options(synchronize_session=False)
    )


def _delete_notes_of(session: Session, chat_id: ChatId, drop: NotesDrop) -> None:
    """Delete a chat's notes: every row it wrote, or only its live ones.

    Arguments:
        session: The open transactional session.
        chat_id: The chat whose notes go.
        drop: ``"all"`` to delete its tombstones too, ``"live"`` to keep them.
    """
    stmt = delete(ProjectNoteRow).where(ProjectNoteRow.chat_id == chat_id)
    if drop == "live":
        stmt = stmt.where(ProjectNoteRow.deleted == false())
    session.execute(stmt)


def _drop_chat_notes(
    session: Session, chat_id: ChatId, project_id: ProjectId | None, drop: NotesDrop
) -> None:
    """Delete a chat's notes and clear its project's frozen blocks.

    Arguments:
        session: The open transactional session.
        chat_id: The chat whose notes go.
        project_id: The chat's project before any move in this transaction.
        drop: ``"all"`` to delete its tombstones too, ``"live"`` to keep them.
    """
    _delete_notes_of(session, chat_id, drop)
    if project_id is not None:
        _clear_frozen_blocks(session, project_id)


def _insert_note(
    session: Session, project_id: ProjectId, chat_id: ChatId | None, content: str
) -> ProjectNote:
    """Add a new live note inside the caller's transaction.

    Arguments:
        session: The open transactional session.
        project_id: The project the note belongs to.
        chat_id: The chat the note came from, or None.
        content: The note text.

    Returns:
        The new note.
    """
    now = time.time()
    note = ProjectNote(
        id=str(uuid.uuid4()),
        project_id=project_id,
        chat_id=chat_id,
        content=content,
        created_at=now,
        updated_at=now,
    )
    session.add(
        ProjectNoteRow(
            id=note.id,
            project_id=note.project_id,
            chat_id=note.chat_id,
            content=note.content,
            created_at=note.created_at,
            updated_at=note.updated_at,
            owner_edited=note.owner_edited,
            deleted=note.deleted,
        )
    )
    return note


def _to_project(row: ProjectRow) -> Project:
    """Map a project row to its dataclass."""
    return Project(
        id=row.id,
        name=row.name,
        instructions=row.instructions,
        memory_overrides=MemoryOverrides.from_dict(row.memory_overrides or {}),
        created_at=row.created_at,
    )


def _to_chat(row: ChatRow, *, with_notes_block: bool = False) -> Chat:
    """Map a chat row to its dataclass (messages are not embedded).

    Arguments:
        row: The chat row.
        with_notes_block: Whether to read the frozen notes block, which the caller
            must have undeferred. Otherwise the block is None and never opened.

    Returns:
        The chat.
    """
    return Chat(
        id=row.id,
        project_id=row.project_id,
        title=row.title,
        created_at=row.created_at,
        origin=row.origin,  # type: ignore[arg-type]
        hidden=bool(row.hidden),
        pinned=bool(row.pinned),
        shared=bool(row.shared),
        last_activity_at=row.last_activity_at,
        user_turns=row.user_turns,
        notes_block=row.notes_block if with_notes_block else None,
        notes_session_at=row.notes_session_at,
        notes_watermark=row.notes_watermark,
    )


def _to_note(row: ProjectNoteRow) -> ProjectNote:
    """Map a project note row to its dataclass."""
    return ProjectNote(
        id=row.id,
        project_id=row.project_id,
        chat_id=row.chat_id,
        content=row.content,
        created_at=row.created_at,
        updated_at=row.updated_at,
        owner_edited=bool(row.owner_edited),
        deleted=bool(row.deleted),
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


def _keyed_message(session: Session, chat_id: ChatId, turn_id: str) -> MessageRow | None:
    """Return the chat's message carrying ``turn_id``, or None."""
    return session.execute(
        select(MessageRow).where(MessageRow.chat_id == chat_id, MessageRow.turn_id == turn_id)
    ).scalar_one_or_none()


def _turn_tool_call_outcome(record: TurnToolCall) -> dict[str, object]:
    """Serialize a recorded tool call into the sealed ``outcome`` payload."""
    return {
        "tool_name": record.tool_name,
        "arguments": record.arguments,
        "status": record.status,
        "output": record.output,
        "error": record.error,
        "decision": record.decision,
    }


def _to_turn_tool_call(row: TurnToolCallRow) -> TurnToolCall:
    """Map a ``turn_tool_calls`` row to its dataclass."""
    outcome = row.outcome
    return TurnToolCall(
        tool_name=str(outcome["tool_name"]),
        arguments=dict(outcome["arguments"]),  # type: ignore[arg-type]
        status=str(outcome["status"]),
        output=outcome.get("output"),  # type: ignore[arg-type]
        error=outcome.get("error"),  # type: ignore[arg-type]
        decision=outcome.get("decision"),  # type: ignore[arg-type]
    )


def _to_message(row: MessageRow) -> Message:
    """Map a message row to its dataclass."""
    return Message(
        role=row.role,
        content=row.content,
        id=row.id,
        chat_id=row.chat_id,
        created_at=row.created_at,
        turn_id=row.turn_id,
        finish_reason=row.finish_reason,
        activity=row.activity,
    )


def _activity_kwargs(activity: list[dict[str, object]] | None) -> dict[str, object]:
    """Return the ``activity`` column value for a new row, or nothing when there is none.

    Left unset, the column stores SQL NULL. A bare ``None`` would be written as a JSON
    ``null`` by the JSON type, which the unlock proof and rotation would read as a
    value.

    Arguments:
        activity: The message's wire-shaped activity items, or None.

    Returns:
        ``{"activity": activity}`` when set, else an empty dict.
    """
    return {} if activity is None else {"activity": activity}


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
