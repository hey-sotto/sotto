# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Keep the agent activity list with an assistant message.

Adds a nullable ``messages.activity``, a sealed JSON list of the turn's settled
activity items (sealed like ``messages.content`` when store encryption is on). A
message stored before this revision, and every user message, has none. Additive on
both dialects; batch mode for SQLite.

Revision ID: e1a3c5d7f9b2
Revises: c6e8a0b2d4f6
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1a3c5d7f9b2"
down_revision: str | None = "c6e8a0b2d4f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add messages.activity."""
    with op.batch_alter_table("messages", schema=None, recreate="never") as batch_op:
        batch_op.add_column(sa.Column("activity", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop messages.activity."""
    with op.batch_alter_table("messages", schema=None) as batch_op:
        batch_op.drop_column("activity")
