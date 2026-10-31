# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Index the sync change log by entity, then sequence.

``SqlSyncStore.changes_since`` with an ``entity`` filter reads ``WHERE entity = ?
AND seq > ? ORDER BY seq``. The tool_policy passes and the project routes run it
for ``tool_toggle`` on every start, unlock, project PATCH and project DELETE.
With only the ``seq`` index that read walks every record in the log, which is
cheap while the log holds only toggles and grows with every entity written
through to it. A composite ``(entity, seq)`` index serves the filter and the
order together. Created in batch mode for SQLite's sake, like the indexes in
the change-log migration.

Revision ID: c2d3e4f5a6b7
Revises: b8c9d0e1f2a3
Create Date: 2026-10-30
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c2d3e4f5a6b7"
down_revision: str | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the ``(entity, seq)`` index to ``sync_records``."""
    with op.batch_alter_table("sync_records", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sync_records_entity"),
            ["entity", "seq"],
            unique=False,
        )


def downgrade() -> None:
    """Drop the ``(entity, seq)`` index."""
    with op.batch_alter_table("sync_records", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sync_records_entity"))
