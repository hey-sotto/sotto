# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Alembic migration environment.

The target metadata is the orchestrator's declarative ``Base.metadata`` and the
database URL is read from the ``DATABASE_URL`` environment variable, never a
hardcoded value, so one set of migrations serves both the native SQLite store
and the containerized Postgres store. The SQLite engine enables foreign-key
enforcement via :func:`orchestrator.db.make_engine`.
"""

from __future__ import annotations

import os

from alembic import context

from orchestrator.db import make_engine
from orchestrator.models import Base

target_metadata = Base.metadata


def _database_url() -> str:
    """Return the SQLAlchemy URL from DATABASE_URL, or fail loudly.

    Returns:
        The configured database URL.

    Raises:
        RuntimeError: If DATABASE_URL is not set.
    """
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set; cannot run migrations")
    return url


def run_migrations_offline() -> None:
    """Run migrations in offline mode, emitting SQL against a URL only."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in online mode against a live connection."""
    engine = make_engine(_database_url())
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
