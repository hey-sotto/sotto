# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A phone's last ``caps.report``: the ``peer_caps`` table.

Adds ``peer_caps``, one row per peer holding the phone's last reported capability keys as sealed
JSON (sealed when store encryption is on). A restarted orchestrator reads it back so its first
prompt warm renders the same tool block as the phone's first turn. Additive on both dialects.

Revision ID: f2b4d6a8c0e1
Revises: e1a3c5d7f9b2
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2b4d6a8c0e1"
down_revision: str | None = "e1a3c5d7f9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create peer_caps."""
    op.create_table(
        "peer_caps",
        sa.Column("peer_id", sa.String(length=128), nullable=False),
        sa.Column("caps", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("peer_id", name=op.f("pk_peer_caps")),
    )


def downgrade() -> None:
    """Drop peer_caps."""
    op.drop_table("peer_caps")
