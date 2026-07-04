# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for DB URL resolution, the store factory, and startup migration.

These cover the wiring half of #69: how ``main.py`` chooses a store from the
``DATABASE_URL`` environment variable, where the SQLite file defaults to (never
the repo tree), and that constructing a SQLite store applies the Alembic schema
at startup.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import inspect

from orchestrator.db import make_engine, resolve_database_url, to_sync_url
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import InMemoryChatStore


def test_resolve_uses_explicit_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit DATABASE_URL is returned verbatim."""
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///tmp/x.db")
    assert resolve_database_url() == "sqlite+pysqlite:///tmp/x.db"


def test_resolve_default_is_outside_repo_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env set, the default SQLite file lives under the user data dir."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    url = resolve_database_url()
    assert url.startswith("sqlite+pysqlite:///")

    db_path = Path(url.removeprefix("sqlite+pysqlite:///"))
    assert db_path.is_absolute()
    repo_root = Path(__file__).resolve().parents[3]
    assert repo_root not in db_path.parents


def test_to_sync_url_normalizes_async_drivers() -> None:
    """Async driver URLs are mapped onto their sync equivalents for the engine."""
    assert to_sync_url("sqlite+aiosqlite:///x.db") == "sqlite+pysqlite:///x.db"
    assert to_sync_url("postgresql+asyncpg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    # An already-sync URL passes through unchanged.
    assert to_sync_url("sqlite+pysqlite:///x.db") == "sqlite+pysqlite:///x.db"
    assert to_sync_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"


def test_to_sync_url_defaults_driverless_postgres_to_psycopg() -> None:
    """A driver-less ``postgresql://`` URL is pinned to the installed psycopg driver.

    SQLAlchemy would otherwise default a bare ``postgresql://`` to psycopg2, which
    SOTTO does not ship, surfacing as a confusing late import error. The scheme is
    authoritative, so the supported sync driver is chosen here instead.
    """
    assert to_sync_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"


def test_build_store_memory_url() -> None:
    """The literal ``memory`` URL selects the in-memory store, no migrations."""
    assert isinstance(build_store("memory"), InMemoryChatStore)


def test_build_store_sqlite_applies_migrations(tmp_path) -> None:
    """Building a SQLite store applies the Alembic schema at startup."""
    db_path = tmp_path / "wired.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    store = build_store(db_url)
    assert isinstance(store, SqlChatStore)

    engine = make_engine(db_url)
    table_names = set(inspect(engine).get_table_names())
    engine.dispose()
    # alembic_version proves the build path was migrations, not create_all.
    assert {"projects", "chats", "messages", "alembic_version"} <= table_names


def test_build_store_normalizes_async_sqlite(tmp_path) -> None:
    """An async SQLite URL is accepted and normalized to a working sync store."""
    db_path = tmp_path / "async.db"
    store = build_store(f"sqlite+aiosqlite:///{db_path}")
    project = store.create_project("ok")
    assert store.get_project(project.id) == project


@pytest.mark.parametrize("db_url", ["mysql://u:p@h/db", "redis://h:6379", "not-a-url"])
def test_build_store_rejects_unknown_scheme(db_url: str) -> None:
    """An unrecognized DATABASE_URL scheme is a startup error (spec section 8).

    The scheme is checked before any engine or migration runs, so the failure is
    immediate and needs no live database.
    """
    with pytest.raises(ValueError, match="unsupported DATABASE_URL scheme"):
        build_store(db_url)


@pytest.mark.postgres
def test_build_store_postgres_yields_sql_store() -> None:
    """A ``postgresql`` URL selects the same SqlChatStore class as SQLite."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres store test is CI-only")
    store = build_store(pg_url)
    assert isinstance(store, SqlChatStore)
