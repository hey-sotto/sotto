# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Move project tool overrides into project-scope tool_policies rows.

``projects.tool_overrides`` was a second source of truth beside the layered
``tool_policies`` table (tools.md section 4.2). This copies each project's JSON
overrides into ``scope='project'`` rows, one per tool, so the turn resolver, the
policy routes, and sync all read the same rows. A name that is not a registered
tool is skipped and logged, since a row for it could never be edited. A row that
already exists for a (tool, project) pair is left alone, so the migration is safe to
repeat and never overwrites a newer edit. The JSON column stays in the schema, unread, so the
migration is reversible and autogenerate stays diff-free. Written with lightweight
table constructs so it runs on SQLite and Postgres alike.

Revision ID: b8c9d0e1f2a3
Revises: f1a2b3c4d5e6
Create Date: 2026-10-30
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Migrations depend on this name (the live registry decides which keys are copied),
# so it must not be renamed or moved.
from orchestrator.tools import is_registered_tool

logger = logging.getLogger("alembic.runtime.migration")

# revision identifiers, used by Alembic.
revision: str = "b8c9d0e1f2a3"
down_revision: str | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_projects = sa.table("projects", sa.column("id", sa.String), sa.column("tool_overrides", sa.JSON))
_policies = sa.table(
    "tool_policies",
    sa.column("id", sa.String),
    sa.column("tool_name", sa.Text),
    sa.column("scope", sa.Text),
    sa.column("scope_id", sa.String),
    sa.column("enabled", sa.Boolean),
    sa.column("confirm", sa.Text),
    sa.column("updated_at", sa.Float),
)


def upgrade() -> None:
    """Copy every project's JSON overrides into project-scope policy rows."""
    connection = op.get_bind()
    existing = {
        (row.tool_name, row.scope_id)
        for row in connection.execute(
            sa.select(_policies.c.tool_name, _policies.c.scope_id).where(
                _policies.c.scope == "project"
            )
        )
    }
    now = time.time()
    new_rows: list[dict[str, object]] = []
    for project in connection.execute(sa.select(_projects.c.id, _projects.c.tool_overrides)):
        overrides = project.tool_overrides
        if not isinstance(overrides, dict):
            continue
        for tool_name, enabled in overrides.items():
            if not isinstance(enabled, bool) or (tool_name, project.id) in existing:
                continue
            if not is_registered_tool(tool_name):
                # A stale name (a removed or misspelled tool) would make the policy
                # routes reject every later edit to this project as unknown_tool.
                logger.warning(
                    "skipping unregistered tool override %r on project %s", tool_name, project.id
                )
                continue
            new_rows.append(
                {
                    "id": str(uuid.uuid4()),
                    "tool_name": tool_name,
                    "scope": "project",
                    "scope_id": project.id,
                    "enabled": enabled,
                    "confirm": None,
                    "updated_at": now,
                }
            )
    if new_rows:
        op.bulk_insert(_policies, new_rows)


def downgrade() -> None:
    """Rebuild each project's JSON overrides from its project-scope rows.

    The rows stay in place (a ``confirm`` override on one has no home in the JSON
    column), and a repeat upgrade skips any pair that already has a row.
    """
    connection = op.get_bind()
    by_project: dict[str, dict[str, bool]] = {}
    for row in connection.execute(
        sa.select(_policies.c.tool_name, _policies.c.scope_id, _policies.c.enabled).where(
            _policies.c.scope == "project"
        )
    ):
        by_project.setdefault(row.scope_id, {})[row.tool_name] = bool(row.enabled)
    for project_id, overrides in by_project.items():
        connection.execute(
            sa.update(_projects)
            .where(_projects.c.id == project_id)
            .values(tool_overrides=overrides)
        )
