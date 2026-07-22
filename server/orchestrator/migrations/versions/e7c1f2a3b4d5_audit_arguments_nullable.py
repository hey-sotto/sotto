# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Audit trail: make tool_invocations.arguments nullable (metadata-only default).

tools.md section 7.4 makes metadata the default posture: an invocation record
stores argument *values* only under audit debug mode, and null otherwise. The
``arguments`` column started ``NOT NULL`` with an empty-object default; this
alters it to nullable so the metadata-only path can persist a true null, distinct
from an empty argument object. Batch mode is used so the ALTER applies on SQLite
as well as Postgres.

Revision ID: e7c1f2a3b4d5
Revises: d5e6f7a8b901
Create Date: 2026-07-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7c1f2a3b4d5"
down_revision: str | None = "d5e6f7a8b901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Relax tool_invocations.arguments to nullable."""
    with op.batch_alter_table("tool_invocations", schema=None) as batch_op:
        batch_op.alter_column(
            "arguments",
            existing_type=sa.JSON(),
            nullable=True,
        )


def downgrade() -> None:
    """Restore the NOT NULL constraint, backfilling any null to an empty object."""
    op.execute("UPDATE tool_invocations SET arguments = '{}' WHERE arguments IS NULL")
    with op.batch_alter_table("tool_invocations", schema=None) as batch_op:
        batch_op.alter_column(
            "arguments",
            existing_type=sa.JSON(),
            nullable=False,
        )
