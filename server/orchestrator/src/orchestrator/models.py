# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""SQLAlchemy declarative schema for projects, chats, and messages.

This is the dialect-neutral persistence schema defined in
``docs/specs/data-and-rest.md`` section 7.2. It carries only the metadata: the
declarative ``Base`` with a deterministic naming convention and the three table
definitions. It owns no store logic and no HTTP handlers; the ``SqlChatStore``
and the REST endpoints build on top of it.

Only types that map cleanly onto both SQLite and Postgres are used, so a single
Alembic migration serves both deployments. Identifiers are stored portably as
``String(36)`` (TEXT on SQLite, VARCHAR(36) on Postgres) rather than a native
UUID column, timestamps are ``Float`` Unix seconds, and per-project tool
overrides are a portable ``JSON`` column.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from orchestrator.encrypted_types import EncryptedJSON, EncryptedText

# Deterministic naming for primary keys, foreign keys, unique constraints, and
# indexes, byte-for-byte from spec section 7.2. Identical names on both dialects
# keep Alembic autogenerate from producing spurious cross-backend diffs.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base carrying the shared, deterministically-named metadata."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Project(Base):
    """A project that groups related chats and carries per-project overrides."""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Encrypted at rest when store encryption is on (issue #311): a project's
    # system prompt is sensitive user content. Plaintext ``TEXT`` otherwise.
    instructions: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    tool_overrides: Mapped[dict[str, bool]] = mapped_column(JSON, nullable=False)
    memory_overrides: Mapped[dict[str, object]] = mapped_column(
        JSON, nullable=False, server_default=text("'{}'")
    )
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class Chat(Base):
    """A chat thread, optionally owned by a project."""

    __tablename__ = "chats"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("projects.id"),
        nullable=True,
    )
    # Encrypted at rest when store encryption is on (issue #311): a completion turn
    # titles its chat from the first message (#396), so the title carries the words
    # of that message. Plaintext ``TEXT`` otherwise.
    title: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    # Where the chat started: ``app`` (typed, or voice mode in the app) or ``wake``
    # (the "Hey sotto" overlay). A wake chat starts hidden until it becomes a
    # conversation (chat organization, voice commands).
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'app'"))
    hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # Whether the chat feeds its project's notes. Off by default: a chat in a
    # project starts private.
    shared: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # The chat list's sort key: the newest recorded turn, else the creation time.
    # The ORM default copies ``created_at`` so every insert path fills it. The
    # constant server default exists only so the migration could add the column NOT
    # NULL to a populated SQLite table without rebuilding it; the migration then
    # backfills it from the chat's newest message, else ``created_at``.
    last_activity_at: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=lambda context: context.get_current_parameters()["created_at"],
        server_default=text("0"),
    )
    user_turns: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # The project notes block this chat's session started with, frozen so a note
    # written mid-session never changes the system message (prompt cache). It holds
    # note text, so it is sealed at rest like a message. Deferred, like
    # ``sync_records.fields``: decryption happens when a column is loaded, and only
    # the turn path wants the block, so a listing never opens a page of sealed
    # blocks it does not show, and a locked store still lists untitled chats.
    # ``SqlChatStore.get_chat`` undefers it.
    notes_block: Mapped[str | None] = mapped_column(EncryptedText, nullable=True, deferred=True)
    notes_session_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The ``created_at`` of the newest message note extraction has read.
    notes_watermark: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (
        # Filtered, most-recent-activity-first chat list query (spec section 4.5).
        Index(None, "project_id", "last_activity_at", "id"),
        # The hidden (voice commands) and listed (recents) chat lists.
        Index(None, "hidden", "last_activity_at", "id"),
    )


class ProjectNote(Base):
    """One short note a shared chat contributed to its project.

    The notes are written by background extraction from a shared chat, or edited
    by the owner, and rendered into the project's system text. ``chat_id`` is the
    chat the note came from (null for a note with no source chat). A note the
    owner deleted stays as a tombstone (``deleted``) that keeps its text, so a
    later extraction cannot write the same note back. ``owner_edited`` marks a
    note extraction and the cap merge must never rewrite.
    """

    __tablename__ = "project_notes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("projects.id"),
        nullable=False,
    )
    chat_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("chats.id"),
        nullable=True,
    )
    # Note text is sealed at rest when store encryption is on, like messages.
    content: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    owner_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())

    __table_args__ = (
        # A project's notes, oldest first.
        Index(None, "project_id", "created_at"),
        # A chat's notes: the live-notes check, the deletes on a move, a make
        # private and an extraction write, and the foreign-key check on every chat
        # delete.
        Index(None, "chat_id"),
    )


class Message(Base):
    """A single message belonging to a chat."""

    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    chat_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("chats.id"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    # Encrypted at rest when store encryption is on (issue #311): message bodies
    # are the primary sensitive payload. Plaintext ``TEXT`` otherwise.
    content: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    # The client's id for the turn a user message started (X-Sotto-Turn-Id), the
    # retry key of api.md 7.7. Null for every other message. Never exposed.
    turn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Why an assistant reply ended, kept so a retried turn replays the same reason.
    finish_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The turn's settled activity items (wire-shaped dicts) on an assistant reply.
    # Sealed like ``content`` when store encryption is on: labels and details can
    # hold a search query or a model's reasoning. Null for a user message and for
    # a reply stored before the activity list existed.
    activity: Mapped[list[dict[str, object]] | None] = mapped_column(EncryptedJSON, nullable=True)

    __table_args__ = (
        # Chronological message list query (spec section 4.7).
        Index(None, "chat_id", "created_at", "id"),
        # One message per (chat, turn id). A plain unique index is enough: SQLite
        # and Postgres both treat NULLs as distinct, so unkeyed messages never clash.
        Index("ix_messages_chat_id_turn_id", "chat_id", "turn_id", unique=True),
    )


class TurnToolCall(Base):
    """One tool call a keyed turn ran, kept so a retry reuses its result (#445).

    Keyed by ``(chat_id, turn_id, call_index)``. ``outcome`` seals the tool name,
    arguments, status and result like message text, since arguments and output can
    hold message bodies and numbers. The chat link is a Python-driven cascade, like
    messages.
    """

    __tablename__ = "turn_tool_calls"

    chat_id: Mapped[str] = mapped_column(String(36), ForeignKey("chats.id"), primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    call_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    outcome: Mapped[dict[str, object]] = mapped_column(EncryptedJSON, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class LocalTurn(Base):
    """The ledger of phone-reported local turns, one row per record (fast-path design 2).

    The primary key ``(peer_id, turn_id)`` is what makes ``POST /v1/local-turns``
    idempotent: a retry, or two sends of one record at once, finds the row and stores
    nothing. It holds ids only (the words live in the sealed ``messages`` rows), so
    nothing here is sealed. ``peer_id`` is the verified peer, or the empty string when
    the deployment runs without one. The chat link is a Python-driven cascade, like
    ``turn_tool_calls``.
    """

    __tablename__ = "local_turns"

    peer_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(36), ForeignKey("chats.id"), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        # The cascades on a chat or project delete.
        Index(None, "chat_id"),
    )


class ToolPolicy(Base):
    """One tool's enablement and confirmation override at a single scope.

    The ``tool_policy`` table from tools.md section 4.2: global, project, and chat
    scopes layer narrowest-wins into an effective enablement. ``scope_id`` is null
    for the global scope, so uniqueness of the global row is enforced by the
    store's upsert (SQL leaves nulls distinct in a UNIQUE constraint); the
    constraint still enforces uniqueness for the non-null project and chat rows.
    ``enabled`` is a portable ``Boolean`` (INTEGER on SQLite, BOOLEAN on
    Postgres); ``updated_at`` is the last-write-wins key for phone-edit sync.
    """

    __tablename__ = "tool_policies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    scope_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    confirm: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        # Unique on the scope key (tools.md section 4.2).
        UniqueConstraint("tool_name", "scope", "scope_id"),
        # Scoped lookup of a project's or chat's overrides.
        Index(None, "scope", "scope_id"),
    )


class ToolInvocation(Base):
    """One audited tool invocation (tools.md section 7).

    Append-only: the orchestrator records a row per tool call it dispatches, so
    every invocation is auditable (epic #7). ``chat_id`` is a plain identifier
    rather than a foreign key so an audit row is never lost to a missing or
    later-deleted chat; audit durability is decoupled from referential integrity.
    ``arguments`` is a portable, nullable ``JSON`` column: null is the default
    metadata-only posture (tools.md section 7.4), populated with the validated
    argument values only under audit debug mode. The confirmation and result
    fields are the resolved policy and terminal status from tools.md section 3.
    """

    __tablename__ = "tool_invocations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    chat_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    turn_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    invocation_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    risk: Mapped[str] = mapped_column(Text, nullable=False)
    executor: Mapped[str] = mapped_column(Text, nullable=False)
    # Encrypted at rest when store encryption is on (issue #311): the validated
    # argument values can hold message bodies, phone numbers, and other sensitive
    # payloads. Native ``JSON`` otherwise.
    arguments: Mapped[dict[str, object] | None] = mapped_column(EncryptedJSON, nullable=True)
    requires_confirmation: Mapped[bool] = mapped_column(Boolean, nullable=False)
    decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    peer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # True when the result was reused from an earlier run of the same turn and the
    # tool was not dispatched again (#445), so counting executions skips the row.
    reused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Who dispatched the call: ``mac`` for the orchestrator, ``phone`` for an
    # invocation the phone reported after running it itself (fast-path design 2).
    source: Mapped[str] = mapped_column(Text, nullable=False, default="mac", server_default="mac")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        # Chat-filtered newest-first audit list query (leading chat_id).
        Index(None, "chat_id", "created_at", "id"),
    )


class Memory(Base):
    """One durable, cross-chat memory record (memory.md section 1).

    The scope-agnostic half of the memory row: the embeddable ``content`` and the
    retention and sync bookkeeping. The 768-float ``embedding`` never lives here;
    it is held in the ``memory_vec`` vector index keyed by ``id`` (memory.md
    sections 1.2, 2), so a row stays cheap to serialize and impossible to leak
    over the wire by accident.

    ``scope`` and ``project_id`` are coupled by a DB CHECK (memory.md section 1.1):
    a global row carries no project and a project row must name one. ``project_id``
    is a plain identifier rather than a foreign key so the shared cross-backend
    store contract (memory.md section 8.1) enforces identical, FK-free behavior on
    every backend, mirroring how ``ToolInvocation.chat_id`` decouples an audit row
    from referential integrity. ``deleted_at`` is the soft-delete tombstone the
    retention sweep sets before the grace-window purge (memory.md section 3.4);
    a live row has it null.
    """

    __tablename__ = "memory"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Encrypted at rest when store encryption is on (issue #311): the memory text is
    # sensitive. Recall stays off under encryption (the plaintext-derived embeddings
    # in ``memory_vec`` would still leak meaning), so an encrypted deployment only
    # ever reads this back over the management surface. Plaintext ``TEXT`` otherwise.
    content: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_used_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    use_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False)
    deleted_at: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (
        # The load-bearing scope/project coupling (memory.md section 1.1), enforced
        # in the database as defense in depth behind the store's Python validation.
        CheckConstraint(
            "(scope = 'global' AND project_id IS NULL) "
            "OR (scope = 'project' AND project_id IS NOT NULL)",
            name="scope_project_coupled",
        ),
        # Management listing filtered by scope and project (memory.md section 6).
        Index(None, "scope", "project_id"),
    )


class SyncRecord(Base):
    """One entity's latest synced state and the ``seq`` it was assigned (sync.md 12).

    The compacted change log: exactly one row per entity id, holding either the
    current ``fields`` payload (an upsert) or a cleared payload with ``deleted``
    set (a tombstone, sync.md section 9). ``seq`` is unique and strictly
    increasing, so a phone pulls by cursor with a plain ordered range scan.

    ``id`` is wider than the other tables' ``String(36)`` because a ``tool_toggle``
    is keyed by its deterministic ``tool:{scope}:{tool_id}`` encoding rather than a
    UUID (sync.md section 3). ``parent_id`` records the entity this row cascades
    from (a chat's project, a message's chat, a project-scoped toggle's or memory's
    project) so a parent delete emits explicit child tombstones (section 9.1); it
    is a plain identifier, not a foreign key, because a child may legitimately
    arrive before its parent (section 7.6). Timestamps here are integer Unix
    milliseconds, the LWW clock of section 4, not the float seconds the REST
    tables use.
    """

    __tablename__ = "sync_records"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_by: Mapped[str] = mapped_column(Text, nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    parent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Encrypted at rest when store encryption is on (issue #370): the payload is a
    # copy of the same sensitive values the REST tables hold (a message's content,
    # a project's instructions, a memory's text), so it gets the same envelope the
    # sensitive columns got in #311. The crypto boundary is the store's column edge,
    # below sync (sync.md section 4.1), so the wire and the phone mirror are
    # unaffected: LWW compares timestamps, never field content. Native JSON
    # otherwise, so the DDL is unchanged.
    #
    # Deferred because decryption happens when the column is loaded, not when the
    # attribute is read: most of the store's work on a row (the LWW comparison, the
    # cascade sweep, the tombstone GC) needs only the envelope, and loading it
    # eagerly would make those paths require the session key they have no use for.
    # The two readers that do want the payload undefer it explicitly, so the pull
    # page stays a single query (see ``sync_store``).
    fields: Mapped[dict[str, object] | None] = mapped_column(
        EncryptedJSON, nullable=True, deferred=True
    )

    __table_args__ = (
        # The cascade lookup: every live row hanging off a deleted parent.
        Index(None, "parent_id", "deleted"),
        # The tombstone GC sweep (sync.md section 9.2).
        Index(None, "deleted", "updated_at"),
        # A one-entity read of the log in seq order (``changes_since(entity=...)``),
        # which the tool_policy passes and the project routes run.
        Index(None, "entity", "seq"),
    )


class SyncMeta(Base):
    """The sync store's singleton epoch, sequence, and GC watermark (sync.md 8, 9.2).

    Exactly one row (``id`` 1). ``seq`` is the monotonic sync sequence rather than
    a derived ``MAX(seq)`` so tombstone collection can never make it regress and
    hand out a value a phone has already seen. ``gc_watermark`` is the highest
    ``seq`` whose tombstone has been collected, which is what tells the Mac a
    long-offline phone can no longer resume incrementally.
    """

    __tablename__ = "sync_meta"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    epoch: Mapped[str] = mapped_column(String(36), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gc_watermark: Mapped[int] = mapped_column(BigInteger, nullable=False)


class PermissionGrant(Base):
    """One audited ``caps.report`` snapshot of granted capabilities (tools.md 7).

    Append-only: a row per capability snapshot the phone reports, so the granted
    permission set and the Shizuku state are auditable over time. ``granted`` is
    the full capability-key list as a portable ``JSON`` column, so the trail is
    the sequence of states rather than an inferred diff.
    """

    __tablename__ = "permission_grants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    peer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Encrypted at rest when store encryption is on (issue #311): the granted
    # capability set is sensitive metadata about the device. Native ``JSON`` otherwise.
    granted: Mapped[list[str]] = mapped_column(EncryptedJSON, nullable=False)
    shizuku: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        # Newest-first grant-snapshot list query.
        Index(None, "created_at", "id"),
    )


class PeerCaps(Base):
    """A phone's last ``caps.report``, kept so a restarted orchestrator warms the right prompt.

    One row per peer. ``caps`` is sealed JSON (``granted``, ``requestable``, ``shizuku``) holding
    capability keys only, never a contact, device or account identifier. It is not exposed
    through REST and never enters the sync log.
    """

    __tablename__ = "peer_caps"

    peer_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    caps: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class StoreCanary(Base):
    """The store key canary: one sealed known value that proves the session key (#372).

    Exactly one row (``id`` 1). ``envelope`` is a ``sotto:enc:v1:`` envelope made
    explicitly with :func:`orchestrator.crypto.encrypt_with_key`, so it is plain
    ``Text`` here (no sealed column type): unlock must read it before any key is held.
    It is not exposed through REST and never enters the sync log.
    """

    __tablename__ = "store_canary"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    envelope: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)
