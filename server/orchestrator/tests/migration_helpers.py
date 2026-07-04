# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Shared fixtures and helpers for orchestrator tests.

The schema and migration tests build a real database from the Alembic baseline
(never ``create_all``) and reflect it back, so these helpers centralize the
Alembic invocation and the engine construction every such test needs.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

# Repository path to the orchestrator package root (the directory holding
# ``migrations/`` and ``pyproject.toml``).
ORCHESTRATOR_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ORCHESTRATOR_ROOT / "migrations" / "alembic.ini"


def make_alembic_config(db_url: str) -> Config:
    """Build an Alembic config bound to a database URL.

    The migration ``env.py`` reads the URL from the ``DATABASE_URL`` environment
    variable, so callers must also set that variable (via ``monkeypatch.setenv``)
    before running a command. The URL is additionally stored as the config's main
    option for parity and debuggability.

    Arguments:
        db_url: A SQLAlchemy URL the migration should target.

    Returns:
        A configured :class:`alembic.config.Config`.
    """
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", db_url)
    return config


def upgrade_head(db_url: str) -> None:
    """Run ``alembic upgrade head`` against the given URL."""
    command.upgrade(make_alembic_config(db_url), "head")
