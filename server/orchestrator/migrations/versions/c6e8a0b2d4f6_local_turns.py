# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Phone-reported local turns: the ``local_turns`` ledger and ``tool_invocations.source``.

Adds the ``local_turns`` table, unique on ``(peer_id, turn_id)``, that makes
``POST /v1/local-turns`` idempotent, and ``tool_invocations.source`` (``mac`` for a
call the orchestrator dispatched, ``phone`` for one the phone reports). The
``source`` default backfills every existing row as ``mac``. Additive on both
dialects; batch mode is used so the migration applies on SQLite as well as Postgres.

Revision ID: c6e8a0b2d4f6
Revises: b3d5f7a9c1e2
Create Date: 2026-11-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6e8a0b2d4f6"
down_revision: str | None = "b3d5f7a9c1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create local_turns and add tool_invocations.source, backfilled to ``mac``."""
    op.create_table(
        "local_turns",
        sa.Column("peer_id", sa.String(length=128), nullable=False),
        sa.Column("turn_id", sa.String(length=64), nullable=False),
        sa.Column("chat_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_id"], ["chats.id"], name=op.f("fk_local_turns_chat_id_chats")
        ),
        sa.PrimaryKeyConstraint("peer_id", "turn_id", name=op.f("pk_local_turns")),
    )
    with op.batch_alter_table("local_turns", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_local_turns_chat_id"), ["chat_id"], unique=False)

    with op.batch_alter_table("tool_invocations", schema=None, recreate="never") as batch_op:
        batch_op.add_column(sa.Column("source", sa.Text(), nullable=False, server_default="mac"))


def downgrade() -> None:
    """Drop tool_invocations.source and the local_turns table."""
    with op.batch_alter_table("tool_invocations", schema=None) as batch_op:
        batch_op.drop_column("source")

    with op.batch_alter_table("local_turns", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_local_turns_chat_id"))
    op.drop_table("local_turns")
