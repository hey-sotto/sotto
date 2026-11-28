# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Store key canary: one sealed known value proving the session key (#372).

Creates ``store_canary``, a single-row table (``id`` is always 1) holding a
``sotto:enc:v1:`` envelope of a fixed plaintext. ``POST /v1/unlock`` opens it with the
offered key to detect a wrong store key. The envelope is plain ``TEXT`` on purpose, so
it reads while the process is locked.

Revision ID: a9b8c7d6e5f4
Revises: d3e4f5a6b7c8
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a9b8c7d6e5f4"
down_revision: str | None = "d3e4f5a6b7c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the single-row canary table."""
    op.create_table(
        "store_canary",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("envelope", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_store_canary_single_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_canary")),
    )


def downgrade() -> None:
    """Drop the canary table."""
    op.drop_table("store_canary")
