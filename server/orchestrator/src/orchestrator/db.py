# SPDX-License-Identifier: AGPL-3.0-only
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

from sqlalchemy import Engine, create_engine, event, make_url

# The orchestrator package root (the directory holding ``migrations/`` and
# ``pyproject.toml``), reached from ``src/orchestrator/db.py``. The Alembic
# config and the migration scripts live here, so a startup migration can find
# them no matter the process working directory.
_COMPONENT_ROOT = Path(__file__).resolve().parents[2]


def alembic_ini_path() -> Path:
    """Locate ``alembic.ini`` for a source checkout or a frozen (PyInstaller) build.

    A frozen build has no ``src/`` layout: the packaging spec ships ``migrations/`` as
    data at the root of the bundle (``sys._MEIPASS``), so the source-relative path
    would point outside it.

    Returns:
        The path to ``migrations/alembic.ini``.
    """
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", "")) / "migrations" / "alembic.ini"
    return _COMPONENT_ROOT / "migrations" / "alembic.ini"


ALEMBIC_INI = alembic_ini_path()

#: Seconds a SQLite writer waits for the write lock (pysqlite's own default).
SQLITE_BUSY_TIMEOUT_S = 5.0

# Async SQLAlchemy drivers mapped onto their synchronous equivalents. The
# ChatStore contract is synchronous, so the store always drives a sync engine
# even when a config layer hands us an async URL (the config-and-secrets default
# is ``sqlite+aiosqlite``). Normalizing here keeps both URL conventions working.
_ASYNC_TO_SYNC_DRIVER = {
    "aiosqlite": "pysqlite",
    "asyncpg": "psycopg",
}


class StoreUnavailableError(RuntimeError):
    """Raised when a store expected to already exist is missing at startup.

    The orchestrator fails closed rather than creating a fresh empty store on the
    boot disk. Silently recreating the store would be data loss and a security
    regression when an operator has placed it on a separate volume (for example a
    dedicated encrypted APFS volume) that is not mounted. See
    config-and-secrets.md section 8.1 and epic #309.
    """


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
    # A driver error must never print bound values: they are sealed envelopes and,
    # for a plaintext column, the content itself.
    kwargs.setdefault("hide_parameters", True)
    if make_url(db_url).get_backend_name() == "sqlite":
        # Writers queue on SQLite's single write lock; say how long they wait
        # instead of leaning on pysqlite's implicit default.
        connect_args = dict(kwargs.get("connect_args") or {})  # type: ignore[call-overload]
        connect_args.setdefault("timeout", SQLITE_BUSY_TIMEOUT_S)
        kwargs["connect_args"] = connect_args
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
    driver sotto ships, since SQLAlchemy would otherwise default it to the absent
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


def default_data_dir() -> Path:
    """Return the per-user directory the orchestrator keeps its durable state in.

    On macOS this is the app's Application Support directory; elsewhere it is the
    XDG data directory. Both are absolute, per-user, per-deployment locations, so a
    checkout never accumulates state and a service started with ``/`` as its working
    directory (launchd does that) never tries to write to a read-only root.

    Returns:
        The absolute path to the data directory. It need not exist yet.
    """
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SOTTO"
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / "sotto"


def _default_db_path() -> Path:
    """Return the default SQLite file location, outside the repository tree.

    Returns:
        The absolute path to the default SQLite database file, in
        :func:`default_data_dir`.
    """
    return default_data_dir() / "sotto.db"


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


def _sqlite_file_path(db_url: str) -> Path | None:
    """Return the on-disk path of a file-backed SQLite URL, or None otherwise.

    A non-SQLite URL (Postgres) and an in-memory SQLite URL have no local file to
    guard, so both yield None. Only ``sqlite...:///<path>`` with a real path yields
    a :class:`~pathlib.Path`.

    Arguments:
        db_url: A SQLAlchemy URL, possibly naming a sync or async SQLite driver.

    Returns:
        The SQLite file path, or None when the URL is not a file-backed SQLite URL.
    """
    if not db_url.startswith("sqlite") or ":memory:" in db_url:
        return None
    _scheme, sep, rest = db_url.partition(":///")
    if not sep or not rest:
        return None
    return Path(rest)


def preflight_store(db_url: str, *, require_existing: bool) -> None:
    """Fail closed when a store expected to already exist is missing.

    When ``require_existing`` is set and the URL is a file-backed SQLite store, the
    store file itself must already exist (config-and-secrets.md section 8.1). An
    absent store file means the configured location, typically a dedicated
    encrypted volume, is not mounted, so the orchestrator refuses to start rather
    than let :func:`run_migrations` create a fresh empty store on the boot disk.

    The check is on the store file, not just its parent directory, so it fails
    closed on both deployments: macOS drops the mount point on eject (the parent is
    gone), while a Linux mount point is a persistent directory that still exists,
    empty, when nothing is mounted on it. Checking for the file catches the empty
    Linux mount point too. The consequence is that a first run does not happen with
    the flag armed: initialize the store once with ``SOTTO_STORE_REQUIRE_EXISTING``
    off (the zero-config default), then arm it. With the flag off this is a no-op
    and the store is created as before.

    Arguments:
        db_url: The resolved (sync) SQLAlchemy URL for the store.
        require_existing: Whether an absent store file is a fatal error.

    Raises:
        StoreUnavailableError: If ``require_existing`` is set and the SQLite store
            file is absent.
    """
    if not require_existing:
        return
    path = _sqlite_file_path(db_url)
    if path is None:
        return
    if not path.exists():
        raise StoreUnavailableError(
            f"store file {path} is not present, but SOTTO_STORE_REQUIRE_EXISTING is "
            "set: refusing to create a fresh empty store on the boot disk. Mount the "
            "configured store volume, or unset SOTTO_STORE_REQUIRE_EXISTING to create "
            "the store on first run. See config-and-secrets.md section 8.1."
        )


def run_migrations(db_url: str, *, require_existing: bool | None = None) -> None:
    """Bring a database to the current schema with ``alembic upgrade head``.

    The migration ``env.py`` reads the target URL from ``DATABASE_URL``, so that
    variable is set to ``db_url`` for the duration of the call. For a SQLite file
    the parent directory is created first, since SQLite will not create missing
    directories on connect.

    A store-availability preflight (:func:`preflight_store`) runs before that
    directory is created, so every store construction path (chat, memory, audit,
    sync) fails closed uniformly when an expected store is missing, rather than the
    guard living on one caller. ``require_existing`` defaults to resolving
    ``SOTTO_STORE_REQUIRE_EXISTING`` from the environment when None.

    Arguments:
        db_url: A synchronous SQLAlchemy URL to migrate.
        require_existing: Whether an absent store is a fatal error. None resolves it
            from ``SOTTO_STORE_REQUIRE_EXISTING`` (off by default).

    Raises:
        StoreUnavailableError: If fail-closed startup is armed and the SQLite store
            file is absent (see :func:`preflight_store`).
    """
    from alembic import command
    from alembic.config import Config

    if require_existing is None:
        from orchestrator.config import load_store_require_existing

        require_existing = load_store_require_existing()
    preflight_store(db_url, require_existing=require_existing)

    if db_url.startswith("sqlite") and ":memory:" not in db_url:
        path = db_url.split(":///", 1)[-1]
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)

    config = Config(str(alembic_ini_path()))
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
