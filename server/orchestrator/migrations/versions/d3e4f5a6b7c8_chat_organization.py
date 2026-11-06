# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Chat organization: per-chat state and the project_notes table.

Adds the columns behind voice commands, pins, sharing and project notes to
``chats``: ``origin`` (``app`` or ``wake``), the ``hidden``, ``pinned`` and
``shared`` flags, ``last_activity_at`` (the new list sort key), ``user_turns``,
the session-frozen ``notes_block`` (sealed under store encryption, so plain
``TEXT`` in the DDL) with its ``notes_session_at``, and the extraction
``notes_watermark``. The server defaults backfill existing rows during the ALTER.
``last_activity_at`` is added NOT NULL with a constant ``0`` server default, then
backfilled from the chat's newest message (its ``created_at`` when it has none),
so a conversation continued after it started sorts by when it was last used.
``user_turns`` is backfilled with the count of the chat's user messages. Both read
only ``messages.created_at`` and ``messages.role``, which are plain columns even
under store encryption, so the backfill is one portable ``UPDATE`` that opens no
sealed value.

Every ``chats`` change runs with ``recreate="never"``, so SQLite applies it with a
native ``ALTER TABLE`` instead of rebuilding the table. A rebuild drops ``chats``,
and with foreign keys enforced (``db.make_engine``) that drop fails as soon as any
message references a chat. Making a nullable column NOT NULL would need that
rebuild on SQLite, which is why ``last_activity_at`` takes the server default
instead. Native ``DROP COLUMN`` (SQLite 3.35+) serves the downgrade the same way.

The chat list index moves from ``(project_id, created_at, id)`` to
``(project_id, last_activity_at, id)``, and a ``(hidden, last_activity_at, id)``
index serves the hidden and listed chat lists.

The new ``project_notes`` table holds the short notes a shared chat contributes to
its project (``content`` sealed under store encryption, plain ``TEXT`` in the DDL),
indexed by ``(project_id, created_at)`` for a project's list and by ``chat_id`` for
a chat's notes and the foreign-key check on a chat delete.
Batch mode is used so the migration applies on SQLite as well as Postgres.

Revision ID: d3e4f5a6b7c8
Revises: c2d3e4f5a6b7
Create Date: 2026-11-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d3e4f5a6b7c8"
down_revision: str | None = "c2d3e4f5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the chat organization columns and indexes, and create project_notes."""
    with op.batch_alter_table("chats", schema=None, recreate="never") as batch_op:
        batch_op.add_column(
            sa.Column("origin", sa.Text(), nullable=False, server_default=sa.text("'app'"))
        )
        batch_op.add_column(
            sa.Column("hidden", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("shared", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("last_activity_at", sa.Float(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("user_turns", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(sa.Column("notes_block", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("notes_session_at", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("notes_watermark", sa.Float(), nullable=True))

    op.execute(
        sa.text(
            "UPDATE chats SET"
            " last_activity_at = COALESCE("
            "(SELECT MAX(m.created_at) FROM messages m WHERE m.chat_id = chats.id),"
            " created_at),"
            " user_turns = ("
            "SELECT COUNT(*) FROM messages m WHERE m.chat_id = chats.id AND m.role = 'user')"
        )
    )

    with op.batch_alter_table("chats", schema=None, recreate="never") as batch_op:
        batch_op.drop_index(batch_op.f("ix_chats_project_id"))
        batch_op.create_index(
            batch_op.f("ix_chats_project_id"),
            ["project_id", "last_activity_at", "id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_chats_hidden"),
            ["hidden", "last_activity_at", "id"],
            unique=False,
        )

    op.create_table(
        "project_notes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("chat_id", sa.String(length=36), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("owner_edited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(
            ["chat_id"], ["chats.id"], name=op.f("fk_project_notes_chat_id_chats")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_project_notes_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_notes")),
    )
    with op.batch_alter_table("project_notes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_project_notes_project_id"),
            ["project_id", "created_at"],
            unique=False,
        )
        batch_op.create_index(batch_op.f("ix_project_notes_chat_id"), ["chat_id"], unique=False)


def downgrade() -> None:
    """Drop project_notes, restore the created_at chat index, and drop the columns."""
    with op.batch_alter_table("project_notes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_project_notes_chat_id"))
        batch_op.drop_index(batch_op.f("ix_project_notes_project_id"))
    op.drop_table("project_notes")

    with op.batch_alter_table("chats", schema=None, recreate="never") as batch_op:
        batch_op.drop_index(batch_op.f("ix_chats_hidden"))
        batch_op.drop_index(batch_op.f("ix_chats_project_id"))
        batch_op.create_index(
            batch_op.f("ix_chats_project_id"),
            ["project_id", "created_at", "id"],
            unique=False,
        )
        batch_op.drop_column("notes_watermark")
        batch_op.drop_column("notes_session_at")
        batch_op.drop_column("notes_block")
        batch_op.drop_column("user_turns")
        batch_op.drop_column("last_activity_at")
        batch_op.drop_column("shared")
        batch_op.drop_column("pinned")
        batch_op.drop_column("hidden")
        batch_op.drop_column("origin")
