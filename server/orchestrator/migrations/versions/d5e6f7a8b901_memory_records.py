# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Durable memory records: the memory table.

Creates the ``memory`` table from memory.md section 1: the scope-agnostic durable
memory row (content, scope, source, retention and sync bookkeeping) backing the
``SqlMemoryStore``. The 768-float embedding is not here; it lives in the
``memory_vec`` vector index (owned by ``orchestrator.vector_index``, created
idempotently on open) keyed by ``id``. The scope/project coupling is enforced by a
DB CHECK (memory.md section 1.1) and the scope-filtered listing by a composite
index. Batch mode is used for the index so the migration applies on SQLite as well
as Postgres.

Revision ID: d5e6f7a8b901
Revises: a1b2c3d4e5f6
Create Date: 2026-07-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5e6f7a8b901"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the memory table with its coupling CHECK and listing index."""
    op.create_table(
        "memory",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("last_used_at", sa.Float(), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False),
        sa.Column("pinned", sa.Boolean(), nullable=False),
        sa.Column("deleted_at", sa.Float(), nullable=True),
        sa.CheckConstraint(
            "(scope = 'global' AND project_id IS NULL) "
            "OR (scope = 'project' AND project_id IS NOT NULL)",
            name=op.f("ck_memory_scope_project_coupled"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory")),
    )
    with op.batch_alter_table("memory", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_memory_scope"),
            ["scope", "project_id"],
            unique=False,
        )


def downgrade() -> None:
    """Drop the memory table and its index."""
    with op.batch_alter_table("memory", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_memory_scope"))
    op.drop_table("memory")
