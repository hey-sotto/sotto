# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Idempotent turn: message turn ids, recorded tool calls, audit reuse flag.

Adds a nullable ``messages.turn_id`` with a unique ``(chat_id, turn_id)`` index (a
retried turn stores its user message once), the ``turn_tool_calls`` table that keeps
each tool call a turn ran so a rerun reuses the result, and ``tool_invocations.reused``
so an audit row for a reused result says so. Additive on both dialects. Batch mode
is used so the migration applies on SQLite as well as Postgres.

Revision ID: a7f3c9d1e2b4
Revises: a9b8c7d6e5f4
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7f3c9d1e2b4"
down_revision: str | None = "a9b8c7d6e5f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add messages.turn_id and its unique index, turn_tool_calls, and the reuse flag."""
    with op.batch_alter_table("messages", schema=None, recreate="never") as batch_op:
        batch_op.add_column(sa.Column("turn_id", sa.String(length=64), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_messages_chat_id_turn_id"), ["chat_id", "turn_id"], unique=True
        )

    op.create_table(
        "turn_tool_calls",
        sa.Column("chat_id", sa.String(length=36), nullable=False),
        sa.Column("turn_id", sa.String(length=64), nullable=False),
        sa.Column("call_index", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_id"], ["chats.id"], name=op.f("fk_turn_tool_calls_chat_id_chats")
        ),
        sa.PrimaryKeyConstraint(
            "chat_id", "turn_id", "call_index", name=op.f("pk_turn_tool_calls")
        ),
    )

    with op.batch_alter_table("tool_invocations", schema=None, recreate="never") as batch_op:
        batch_op.add_column(
            sa.Column("reused", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    """Drop the reuse flag, turn_tool_calls, and messages.turn_id with its index."""
    with op.batch_alter_table("tool_invocations", schema=None) as batch_op:
        batch_op.drop_column("reused")

    op.drop_table("turn_tool_calls")

    with op.batch_alter_table("messages", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_messages_chat_id_turn_id"))
        batch_op.drop_column("turn_id")
