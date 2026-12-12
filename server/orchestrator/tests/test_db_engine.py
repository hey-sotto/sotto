# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The engine factory pins SQLite's busy timeout and leaves other dialects alone."""

from __future__ import annotations

from orchestrator.db import SQLITE_BUSY_TIMEOUT_S, make_engine


def test_sqlite_engine_sets_an_explicit_busy_timeout(tmp_path) -> None:
    engine = make_engine(f"sqlite+pysqlite:///{tmp_path / 'a.db'}")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("select 1")
            raw = conn.connection.driver_connection
            assert raw is not None
            (millis,) = raw.execute("PRAGMA busy_timeout").fetchone()
        assert millis == int(SQLITE_BUSY_TIMEOUT_S * 1000)
        assert SQLITE_BUSY_TIMEOUT_S == 5.0
    finally:
        engine.dispose()


def test_a_caller_connect_timeout_wins_on_sqlite(tmp_path) -> None:
    engine = make_engine(f"sqlite+pysqlite:///{tmp_path / 'b.db'}", connect_args={"timeout": 1.0})
    try:
        with engine.connect() as conn:
            raw = conn.connection.driver_connection
            (millis,) = raw.execute("PRAGMA busy_timeout").fetchone()
        assert millis == 1000
    finally:
        engine.dispose()


def test_postgres_engine_gets_no_sqlite_connect_args() -> None:
    engine = make_engine("postgresql+psycopg://u:p@localhost/db")
    assert "timeout" not in engine.dialect.create_connect_args(engine.url)[1]
