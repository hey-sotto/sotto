# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tool policy overrides: per-scope tool enablement and confirmation.

Creates the ``tool_policies`` table from tools.md section 4.2: one row per tool
per scope (global, project, or chat) recording enablement and an optional
confirmation override, unique on the scope key, with a scoped lookup index. Batch
mode is used for the index so the migration applies on SQLite as well as
Postgres.

Revision ID: 81f63d5879cc
Revises: 5355e45ab540
Create Date: 2026-07-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "81f63d5879cc"
down_revision: str | None = "5355e45ab540"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the tool_policies table with its unique scope key and index."""
    op.create_table(
        "tool_policies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tool_name", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("scope_id", sa.String(length=36), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("confirm", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_policies")),
        sa.UniqueConstraint(
            "tool_name", "scope", "scope_id", name=op.f("uq_tool_policies_tool_name")
        ),
    )
    with op.batch_alter_table("tool_policies", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tool_policies_scope"),
            ["scope", "scope_id"],
            unique=False,
        )


def downgrade() -> None:
    """Drop the tool_policies table and its index."""
    with op.batch_alter_table("tool_policies", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tool_policies_scope"))
    op.drop_table("tool_policies")
