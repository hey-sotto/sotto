# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Per-project memory sharing controls: projects.memory_overrides.

Adds the ``memory_overrides`` JSON column to ``projects`` (memory.md section 5,
the "Per-project override: yes" knobs). It mirrors ``tool_overrides``: a portable
JSON blob holding only the knobs a project has set, defaulting to ``{}`` so an
existing project inherits every deployment memory default. The server default
backfills existing rows during the ALTER; the application always writes the column
on insert. Batch mode is used so the migration applies on SQLite as well as
Postgres.

Revision ID: a1b2c3d4e5f6
Revises: c4a9e21b7f08
Create Date: 2026-07-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "c4a9e21b7f08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the memory_overrides column, defaulting existing rows to {}."""
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "memory_overrides",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )


def downgrade() -> None:
    """Drop the memory_overrides column."""
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.drop_column("memory_overrides")
