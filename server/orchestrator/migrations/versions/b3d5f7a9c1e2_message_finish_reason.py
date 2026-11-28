# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Keep an assistant reply's finish reason so a retried turn replays it (#445).

Adds a nullable ``messages.finish_reason``. A reply stored before this revision has
none and replays as ``stop``. Additive on both dialects; batch mode for SQLite.

Revision ID: b3d5f7a9c1e2
Revises: a7f3c9d1e2b4
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b3d5f7a9c1e2"
down_revision: str | None = "a7f3c9d1e2b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add messages.finish_reason."""
    with op.batch_alter_table("messages", schema=None, recreate="never") as batch_op:
        batch_op.add_column(sa.Column("finish_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop messages.finish_reason."""
    with op.batch_alter_table("messages", schema=None) as batch_op:
        batch_op.drop_column("finish_reason")
