# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Audit trail: tool invocations and permission-grant snapshots.

Creates the two append-only audit tables from tools.md section 7:
``tool_invocations`` (a row per dispatched tool call, with its arguments,
resolved confirmation and risk, decision, and terminal status) and
``permission_grants`` (a row per ``caps.report`` capability snapshot). Each has a
newest-first list index. Batch mode is used for the indexes so the migration
applies on SQLite as well as Postgres.

Revision ID: c4a9e21b7f08
Revises: 81f63d5879cc
Create Date: 2026-07-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4a9e21b7f08"
down_revision: str | None = "81f63d5879cc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the tool_invocations and permission_grants tables with indexes."""
    op.create_table(
        "tool_invocations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("chat_id", sa.String(length=36), nullable=True),
        sa.Column("turn_id", sa.String(length=36), nullable=True),
        sa.Column("invocation_id", sa.Text(), nullable=True),
        sa.Column("tool_name", sa.Text(), nullable=False),
        sa.Column("risk", sa.Text(), nullable=False),
        sa.Column("executor", sa.Text(), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("requires_confirmation", sa.Boolean(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("peer_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_invocations")),
    )
    with op.batch_alter_table("tool_invocations", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tool_invocations_chat_id"),
            ["chat_id", "created_at", "id"],
            unique=False,
        )

    op.create_table(
        "permission_grants",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("peer_id", sa.Text(), nullable=True),
        sa.Column("granted", sa.JSON(), nullable=False),
        sa.Column("shizuku", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_permission_grants")),
    )
    with op.batch_alter_table("permission_grants", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_permission_grants_created_at"),
            ["created_at", "id"],
            unique=False,
        )


def downgrade() -> None:
    """Drop the permission_grants and tool_invocations tables and their indexes."""
    with op.batch_alter_table("permission_grants", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_permission_grants_created_at"))
    op.drop_table("permission_grants")

    with op.batch_alter_table("tool_invocations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tool_invocations_chat_id"))
    op.drop_table("tool_invocations")
