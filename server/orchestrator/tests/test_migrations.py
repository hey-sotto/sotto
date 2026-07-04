# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Migration-path tests: up/down/up, autogenerate parity, and the SQLite PRAGMA.

The same up/down/up sequence runs against SQLite locally and, when
``SOTTO_TEST_PG_URL`` is set (CI provides an ephemeral Postgres), against
Postgres too. The Postgres case is marked so a local ``uv run pytest`` skips it.
"""

from __future__ import annotations

import os

import pytest
from alembic import command

from migration_helpers import make_alembic_config
from orchestrator.db import make_engine


def _round_trip(db_url: str) -> None:
    """Run upgrade head, downgrade base, upgrade head; each must not raise."""
    config = make_alembic_config(db_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")


def test_sqlite_up_down_up(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The baseline migration applies, reverts, and re-applies on fresh SQLite."""
    db_path = tmp_path / "round_trip.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    _round_trip(db_url)


def test_sqlite_alembic_check_no_diff(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After upgrade head, autogenerate reports no pending diff vs Base.metadata."""
    db_path = tmp_path / "check.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "head")
    # command.check raises if there is any pending schema diff.
    command.check(config)


def test_sqlite_engine_enables_foreign_keys(tmp_path) -> None:
    """The SQLite engine emits PRAGMA foreign_keys=ON on connect."""
    db_path = tmp_path / "pragma.db"
    engine = make_engine(f"sqlite+pysqlite:///{db_path}")
    with engine.connect() as connection:
        result = connection.exec_driver_sql("PRAGMA foreign_keys").scalar()
    engine.dispose()
    assert result == 1


@pytest.mark.postgres
def test_postgres_up_down_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The baseline migration round-trips on an ephemeral Postgres (CI only)."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres migration test is CI-only")
    monkeypatch.setenv("DATABASE_URL", pg_url)
    # Start from a clean slate in case a prior run left tables behind.
    command.downgrade(make_alembic_config(pg_url), "base")
    _round_trip(pg_url)
    command.check(make_alembic_config(pg_url))


@pytest.mark.postgres
def test_postgres_check_no_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autogenerate reports no diff on Postgres after upgrade head (CI only)."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres migration test is CI-only")
    monkeypatch.setenv("DATABASE_URL", pg_url)
    config = make_alembic_config(pg_url)
    command.upgrade(config, "head")
    command.check(config)
