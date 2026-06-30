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

from sqlalchemy import JSON, Float, ForeignKey, Index, MetaData, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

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
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_overrides: Mapped[dict[str, bool]] = mapped_column(JSON, nullable=False)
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
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        # Filtered, most-recent-first chat list query (spec section 4.5).
        Index(None, "project_id", "created_at", "id"),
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
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        # Chronological message list query (spec section 4.7).
        Index(None, "chat_id", "created_at", "id"),
    )
