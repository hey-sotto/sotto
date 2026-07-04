# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Engine construction for the SQL-backed store.

This owns the one place where a SQLAlchemy ``Engine`` is built from a
``DATABASE_URL`` so every caller gets consistent, dialect-correct behavior. The
notable detail is SQLite: foreign keys are off by default there, so the engine
emits ``PRAGMA foreign_keys=ON`` on every new connection. Postgres needs no such
hook. The store logic itself (``SqlChatStore``) lives elsewhere; this module is
schema-and-connection plumbing only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from sqlalchemy import Engine, create_engine, event

# The orchestrator package root (the directory holding ``migrations/`` and
# ``pyproject.toml``), reached from ``src/orchestrator/db.py``. The Alembic
# config and the migration scripts live here, so a startup migration can find
# them no matter the process working directory.
_COMPONENT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = _COMPONENT_ROOT / "migrations" / "alembic.ini"

# Async SQLAlchemy drivers mapped onto their synchronous equivalents. The
# ChatStore contract is synchronous, so the store always drives a sync engine
# even when a config layer hands us an async URL (the config-and-secrets default
# is ``sqlite+aiosqlite``). Normalizing here keeps both URL conventions working.
_ASYNC_TO_SYNC_DRIVER = {
    "aiosqlite": "pysqlite",
    "asyncpg": "psycopg",
}


def make_engine(db_url: str, **kwargs: object) -> Engine:
    """Create a SQLAlchemy engine for a database URL.

    For SQLite URLs a connect-time listener enables foreign-key enforcement,
    which SQLite leaves off by default. Other dialects are returned unmodified.

    Arguments:
        db_url: A SQLAlchemy URL, for example ``sqlite+pysqlite:///path`` or
            ``postgresql+psycopg://...``.
        **kwargs: Forwarded verbatim to :func:`sqlalchemy.create_engine`.

    Returns:
        A configured :class:`sqlalchemy.Engine`.
    """
    engine = create_engine(db_url, **kwargs)
    if engine.dialect.name == "sqlite":
        _enable_sqlite_foreign_keys(engine)
    return engine


def _enable_sqlite_foreign_keys(engine: Engine) -> None:
    """Register a listener that turns on SQLite foreign-key enforcement.

    Arguments:
        engine: The SQLite engine to attach the listener to.
    """

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def to_sync_url(db_url: str) -> str:
    """Normalize a SQLAlchemy URL onto a synchronous driver.

    The store is synchronous, so an async driver name in the URL (for example
    ``sqlite+aiosqlite`` or ``postgresql+asyncpg``) is rewritten to its sync
    counterpart. A driver-less ``postgresql://`` URL is pinned to ``psycopg``, the
    driver SOTTO ships, since SQLAlchemy would otherwise default it to the absent
    psycopg2 and fail late. URLs already naming a sync driver pass through
    unchanged.

    Arguments:
        db_url: A SQLAlchemy URL that may name an async driver or omit one.

    Returns:
        The URL with the driver normalized to a supported sync driver.
    """
    scheme, _, rest = db_url.partition("://")
    backend, plus, driver = scheme.partition("+")
    if not plus and backend == "postgresql":
        return f"postgresql+psycopg://{rest}"
    sync_driver = _ASYNC_TO_SYNC_DRIVER.get(driver)
    if sync_driver is None:
        return db_url
    return f"{backend}+{sync_driver}://{rest}"


def _default_db_path() -> Path:
    """Return the default SQLite file location, outside the repository tree.

    On macOS this is the app's Application Support directory; elsewhere it is the
    XDG data directory. Both are per-user, per-deployment locations so a checkout
    never accumulates a database file.

    Returns:
        The absolute path to the default SQLite database file.
    """
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "SOTTO"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "share") / "sotto"
    return base / "sotto.db"


def resolve_database_url() -> str:
    """Resolve the database URL from the environment, with a SQLite default.

    Reads ``DATABASE_URL`` and returns it verbatim when set. When unset, returns
    a SQLite URL pointing at the per-user default file (:func:`_default_db_path`)
    so a zero-config native run is durable without writing into the repo tree.

    Returns:
        A SQLAlchemy URL for the configured or default database.
    """
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    return f"sqlite+pysqlite:///{_default_db_path()}"


def run_migrations(db_url: str) -> None:
    """Bring a database to the current schema with ``alembic upgrade head``.

    The migration ``env.py`` reads the target URL from ``DATABASE_URL``, so that
    variable is set to ``db_url`` for the duration of the call. For a SQLite file
    the parent directory is created first, since SQLite will not create missing
    directories on connect.

    Arguments:
        db_url: A synchronous SQLAlchemy URL to migrate.
    """
    from alembic import command
    from alembic.config import Config

    if db_url.startswith("sqlite") and ":memory:" not in db_url:
        path = db_url.split(":///", 1)[-1]
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", db_url)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    try:
        command.upgrade(config, "head")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
