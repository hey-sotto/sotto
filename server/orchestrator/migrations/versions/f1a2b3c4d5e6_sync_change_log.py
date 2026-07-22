# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The canonical sync change log and its epoch/sequence meta row.

Creates the two tables backing the Mac-side ``SyncStore`` (docs/specs/sync.md
section 12): ``sync_records``, the compacted change log with one row per entity id
carrying its ``seq``, tombstone flag, and cascade parent, and ``sync_meta``, the
singleton row holding the store epoch (section 8), the monotonic sequence, and the
tombstone GC watermark (section 9.2). Both use only dialect-neutral types so the
one migration chain serves SQLite and Postgres; indexes are created in batch mode
for SQLite's sake.

Revision ID: f1a2b3c4d5e6
Revises: e7c1f2a3b4d5
Create Date: 2026-07-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: str | None = "e7c1f2a3b4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the sync change log and its meta row table."""
    op.create_table(
        "sync_records",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("entity", sa.Text(), nullable=False),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("parent_id", sa.String(length=128), nullable=True),
        sa.Column("fields", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_records")),
        sa.UniqueConstraint("seq", name=op.f("uq_sync_records_seq")),
    )
    with op.batch_alter_table("sync_records", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sync_records_parent_id"),
            ["parent_id", "deleted"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_sync_records_deleted"),
            ["deleted", "updated_at"],
            unique=False,
        )

    op.create_table(
        "sync_meta",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("epoch", sa.String(length=36), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("gc_watermark", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_meta")),
    )


def downgrade() -> None:
    """Drop the sync tables and their indexes."""
    op.drop_table("sync_meta")
    with op.batch_alter_table("sync_records", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sync_records_deleted"))
        batch_op.drop_index(batch_op.f("ix_sync_records_parent_id"))
    op.drop_table("sync_records")
