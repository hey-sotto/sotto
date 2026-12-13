# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Migration-path tests: up/down/up, autogenerate parity, and the SQLite PRAGMA.

The same up/down/up sequence runs against SQLite locally and, when
``SOTTO_TEST_PG_URL`` is set (CI provides an ephemeral Postgres), against
Postgres too. The Postgres case is marked so a local ``uv run pytest`` skips it.
"""

from __future__ import annotations

import json
import os

import pytest
import sqlalchemy as sa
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


def _sync_record_indexes(db_url: str) -> dict[str, list[str]]:
    """Map each ``sync_records`` index name to its column list."""
    engine = make_engine(db_url)
    try:
        indexes = sa.inspect(engine).get_indexes("sync_records")
    finally:
        engine.dispose()
    return {str(index["name"]): list(index["column_names"]) for index in indexes}


def test_sync_records_has_an_entity_seq_index(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A per-entity pull (``WHERE entity = ? AND seq > ? ORDER BY seq``) has its index."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'entity_seq.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "head")
    assert _sync_record_indexes(db_url)["ix_sync_records_entity"] == ["entity", "seq"]

    # Down to the revision before the one that adds it, not "-1": later
    # revisions stack on top of it.
    command.downgrade(config, "b8c9d0e1f2a3")
    assert "ix_sync_records_entity" not in _sync_record_indexes(db_url)


def _seed_chat_with_message(db_url: str) -> None:
    """Insert a project, a chat created at 42.0, and one message in it."""
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO projects (id, name, instructions, tool_overrides, memory_overrides,"
                " created_at) VALUES ('p1', 'Work', NULL, '{}', '{}', 1.0)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO chats (id, project_id, title, created_at)"
                " VALUES ('c1', 'p1', 'Launch', 42.0)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO messages (id, chat_id, role, content, created_at)"
                " VALUES ('m1', 'c1', 'user', 'hi', 43.0)"
            )
        )
    engine.dispose()


def test_chat_organization_backfills_existing_chats(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing chat gets the defaults, its newest message time and its user turn count."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'chat_org.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "c2d3e4f5a6b7")
    _seed_chat_with_message(db_url)

    command.upgrade(config, "head")

    engine = make_engine(db_url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                sa.text(
                    "SELECT origin, hidden, pinned, shared, last_activity_at, user_turns,"
                    " notes_block, notes_session_at, notes_watermark FROM chats"
                )
            ).one()
            message_count = connection.execute(sa.text("SELECT COUNT(*) FROM messages")).scalar()
        inspector = sa.inspect(engine)
        chat_indexes = {
            str(index["name"]): list(index["column_names"])
            for index in inspector.get_indexes("chats")
        }
        note_indexes = {
            str(index["name"]): list(index["column_names"])
            for index in inspector.get_indexes("project_notes")
        }
        nullable = {
            str(column["name"]): column["nullable"] for column in inspector.get_columns("chats")
        }
    finally:
        engine.dispose()
    assert tuple(row) == ("app", 0, 0, 0, 43.0, 1, None, None, None)
    assert message_count == 1
    assert chat_indexes == {
        "ix_chats_project_id": ["project_id", "last_activity_at", "id"],
        "ix_chats_hidden": ["hidden", "last_activity_at", "id"],
    }
    assert note_indexes == {
        "ix_project_notes_project_id": ["project_id", "created_at"],
        "ix_project_notes_chat_id": ["chat_id"],
    }
    assert nullable["last_activity_at"] is False


def _seed_conversation_and_empty_chat(db_url: str) -> None:
    """Insert a project, a three-message conversation, and a chat with no messages.

    The conversation (chat ``c1``, created at 42.0) has two user messages and one
    assistant message, the newest of which (at 45.0) is the user's. The empty chat
    (``c2``) was created at 50.0.
    """
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO projects (id, name, instructions, tool_overrides, memory_overrides,"
                " created_at) VALUES ('p1', 'Work', NULL, '{}', '{}', 1.0)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO chats (id, project_id, title, created_at) VALUES"
                " ('c1', 'p1', 'Launch', 42.0), ('c2', 'p1', NULL, 50.0)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO messages (id, chat_id, role, content, created_at) VALUES"
                " ('m1', 'c1', 'user', 'hi', 43.0),"
                " ('m2', 'c1', 'assistant', 'hello', 44.0),"
                " ('m3', 'c1', 'user', 'and then?', 45.0)"
            )
        )
    engine.dispose()


def _backfilled_activity(db_url: str) -> dict[str, tuple[float, int]]:
    """Upgrade a seeded database to head and read each chat's activity fields.

    Arguments:
        db_url: The database, already at ``c2d3e4f5a6b7`` and seeded.

    Returns:
        Each chat id mapped to its ``(last_activity_at, user_turns)``.
    """
    command.upgrade(make_alembic_config(db_url), "head")
    engine = make_engine(db_url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text("SELECT id, last_activity_at, user_turns FROM chats")
            ).all()
    finally:
        engine.dispose()
    return {str(row[0]): (float(row[1]), int(row[2])) for row in rows}


def test_chat_organization_backfills_activity_from_messages(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Activity is the newest message, else creation; user turns count user messages."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'chat_org_activity.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    command.upgrade(make_alembic_config(db_url), "c2d3e4f5a6b7")
    _seed_conversation_and_empty_chat(db_url)

    assert _backfilled_activity(db_url) == {"c1": (45.0, 2), "c2": (50.0, 0)}


@pytest.mark.postgres
def test_postgres_chat_organization_backfills_activity_from_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The activity backfill gives the same values on Postgres (CI only)."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres migration test is CI-only")
    monkeypatch.setenv("DATABASE_URL", pg_url)
    config = make_alembic_config(pg_url)
    command.downgrade(config, "base")
    command.upgrade(config, "c2d3e4f5a6b7")
    try:
        _seed_conversation_and_empty_chat(pg_url)

        assert _backfilled_activity(pg_url) == {"c1": (45.0, 2), "c2": (50.0, 0)}
    finally:
        command.downgrade(config, "base")


def test_chat_organization_downgrades_with_rows(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Downgrading keeps the chat and its message and restores the old index."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'chat_org_down.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "c2d3e4f5a6b7")
    _seed_chat_with_message(db_url)
    command.upgrade(config, "head")
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO project_notes (id, project_id, chat_id, content, created_at,"
                " updated_at, owner_edited, deleted) VALUES ('n1', 'p1', 'c1', 'x', 1.0, 1.0,"
                " 0, 0)"
            )
        )
    engine.dispose()

    command.downgrade(config, "c2d3e4f5a6b7")

    engine = make_engine(db_url)
    try:
        inspector = sa.inspect(engine)
        assert "project_notes" not in inspector.get_table_names()
        assert {
            str(i["name"]): list(i["column_names"]) for i in inspector.get_indexes("chats")
        } == {"ix_chats_project_id": ["project_id", "created_at", "id"]}
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT id FROM chats")).scalars().all() == ["c1"]
            assert connection.execute(sa.text("SELECT id FROM messages")).scalars().all() == ["m1"]
    finally:
        engine.dispose()


def test_sqlite_engine_enables_foreign_keys(tmp_path) -> None:
    """The SQLite engine emits PRAGMA foreign_keys=ON on connect."""
    db_path = tmp_path / "pragma.db"
    engine = make_engine(f"sqlite+pysqlite:///{db_path}")
    with engine.connect() as connection:
        result = connection.exec_driver_sql("PRAGMA foreign_keys").scalar()
    engine.dispose()
    assert result == 1


def _seed_legacy_overrides(db_url: str) -> str:
    """Insert one project carrying legacy JSON overrides; return its id."""
    engine = make_engine(db_url)
    project_id = "11111111-1111-1111-1111-111111111111"
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO projects (id, name, instructions, tool_overrides, memory_overrides,"
                " created_at) VALUES (:id, 'Work', NULL, :overrides, '{}', 1.0)"
            ),
            {"id": project_id, "overrides": json.dumps({"web_search": True, "send_sms": False})},
        )
    engine.dispose()
    return project_id


def _project_rows(db_url: str) -> dict[str, bool]:
    """Read the project-scope tool_policies rows as a name to enabled map."""
    engine = make_engine(db_url)
    with engine.connect() as connection:
        rows = connection.execute(
            sa.text("SELECT tool_name, enabled FROM tool_policies WHERE scope = 'project'")
        ).all()
    engine.dispose()
    return {name: bool(enabled) for name, enabled in rows}


def test_migration_copies_overrides_into_rows(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Upgrading copies a project's JSON overrides into project-scope policy rows."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'overrides.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "f1a2b3c4d5e6")
    project_id = _seed_legacy_overrides(db_url)

    command.upgrade(config, "head")

    assert _project_rows(db_url) == {"web_search": True, "send_sms": False}
    engine = make_engine(db_url)
    with engine.connect() as connection:
        scope_ids = set(
            connection.execute(
                sa.text("SELECT scope_id FROM tool_policies WHERE scope = 'project'")
            ).scalars()
        )
    engine.dispose()
    assert scope_ids == {project_id}


def test_migration_does_not_overwrite_an_existing_row(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project row that already exists wins over the legacy JSON value."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'existing.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "f1a2b3c4d5e6")
    project_id = _seed_legacy_overrides(db_url)
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO tool_policies (id, tool_name, scope, scope_id, enabled, updated_at)"
                " VALUES ('r1', 'web_search', 'project', :pid, 0, 5.0)"
            ),
            {"pid": project_id},
        )
    engine.dispose()

    command.upgrade(config, "head")

    assert _project_rows(db_url) == {"web_search": False, "send_sms": False}


def test_migration_skips_unregistered_tool_names(
    tmp_path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A JSON key naming no registered tool is not copied (it would 422 later edits)."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'stale.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "f1a2b3c4d5e6")
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO projects (id, name, instructions, tool_overrides, memory_overrides,"
                " created_at) VALUES ('p1', 'Work', NULL, :overrides, '{}', 1.0)"
            ),
            {"overrides": json.dumps({"set_timer": False, "ghost_tool": True})},
        )
    engine.dispose()

    with caplog.at_level("WARNING"):
        command.upgrade(config, "head")

    assert _project_rows(db_url) == {"set_timer": False}
    assert "ghost_tool" in caplog.text


def test_migration_downgrade_restores_the_json_column(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Downgrading rebuilds each project's JSON overrides from its rows."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'down.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "f1a2b3c4d5e6")
    _seed_legacy_overrides(db_url)
    command.upgrade(config, "head")
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(sa.text("UPDATE projects SET tool_overrides = '{}'"))
    engine.dispose()

    command.downgrade(config, "f1a2b3c4d5e6")

    engine = make_engine(db_url)
    with engine.connect() as connection:
        raw = connection.execute(sa.text("SELECT tool_overrides FROM projects")).scalar_one()
    engine.dispose()
    assert json.loads(raw) == {"web_search": True, "send_sms": False}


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


def test_sqlite_idempotent_turn_migration_up_and_down(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn-id migration adds its column, index, table and flag, and removes them."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'turn.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "head")

    def shape() -> tuple[set[str], set[str], set[str], set[str]]:
        engine = make_engine(db_url)
        try:
            inspector = sa.inspect(engine)
            return (
                {c["name"] for c in inspector.get_columns("messages")},
                {str(i["name"]) for i in inspector.get_indexes("messages") if i["unique"]},
                set(inspector.get_table_names()),
                {c["name"] for c in inspector.get_columns("tool_invocations")},
            )
        finally:
            engine.dispose()

    columns, unique_indexes, tables, audit_columns = shape()
    assert {"turn_id", "finish_reason"} <= columns
    assert "ix_messages_chat_id_turn_id" in unique_indexes
    assert "turn_tool_calls" in tables
    assert "reused" in audit_columns

    command.downgrade(config, "a9b8c7d6e5f4")
    columns, unique_indexes, tables, audit_columns = shape()
    assert not {"turn_id", "finish_reason"} & columns
    assert "ix_messages_chat_id_turn_id" not in unique_indexes
    assert "turn_tool_calls" not in tables
    assert "reused" not in audit_columns


def _table_names(db_url: str) -> set[str]:
    from sqlalchemy import create_engine, inspect

    engine = create_engine(db_url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_store_canary_table_comes_and_goes_with_its_migration(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``store_canary`` exists at head, is gone one revision down, and holds one row only."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError

    db_url = f"sqlite+pysqlite:///{tmp_path / 'canary.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "head")
    assert "store_canary" in _table_names(db_url)

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO store_canary VALUES (1, 'e', 0.0)"))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("INSERT INTO store_canary VALUES (2, 'e', 0.0)"))
    finally:
        engine.dispose()

    command.downgrade(config, "d3e4f5a6b7c8")
    assert "store_canary" not in _table_names(db_url)


# --- Local turns and the audit source column (fast-path design 2) ------------------

_AUDIT_ROW = (
    "INSERT INTO tool_invocations (id, tool_name, risk, executor, requires_confirmation,"
    " status, reused, created_at)"
    " VALUES ('i1', 'set_timer', 'low', 'phone', false, 'ok', false, 1.0)"
)


def _local_turns_round_trip(db_url: str) -> None:
    config = make_alembic_config(db_url)
    command.upgrade(config, "b3d5f7a9c1e2")
    engine = make_engine(db_url)
    with engine.begin() as connection:
        connection.execute(sa.text(_AUDIT_ROW))
    engine.dispose()

    command.upgrade(config, "head")

    engine = make_engine(db_url)
    try:
        inspector = sa.inspect(engine)
        with engine.connect() as connection:
            source = connection.execute(sa.text("SELECT source FROM tool_invocations")).scalar()
        pk = inspector.get_pk_constraint("local_turns")["constrained_columns"]
        indexes = [list(i["column_names"]) for i in inspector.get_indexes("local_turns")]
    finally:
        engine.dispose()
    assert source == "mac"
    assert pk == ["peer_id", "turn_id"]
    assert ["chat_id"] in indexes

    command.downgrade(config, "b3d5f7a9c1e2")
    engine = make_engine(db_url)
    try:
        inspector = sa.inspect(engine)
        assert "local_turns" not in inspector.get_table_names()
        assert "source" not in {c["name"] for c in inspector.get_columns("tool_invocations")}
    finally:
        engine.dispose()


def test_local_turns_migration_backfills_source_mac_and_round_trips(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing audit row becomes ``mac``; the ledger is unique on (peer, turn id)."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'local_turns.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    _local_turns_round_trip(db_url)


def test_postgres_local_turns_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same backfill and ledger on Postgres (CI only)."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres migration test is CI-only")
    monkeypatch.setenv("DATABASE_URL", pg_url)
    config = make_alembic_config(pg_url)
    command.downgrade(config, "base")
    try:
        _local_turns_round_trip(pg_url)
    finally:
        command.downgrade(config, "base")


def test_the_migration_history_has_one_head() -> None:
    """Two branches would make ``upgrade head`` ambiguous."""
    from alembic.script import ScriptDirectory

    config = make_alembic_config("sqlite+pysqlite:///:memory:")
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1


def test_migration_adds_nullable_messages_activity_and_round_trips(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The column is nullable, old rows read None, and downgrade then upgrade works."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'activity.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    config = make_alembic_config(db_url)
    command.upgrade(config, "c6e8a0b2d4f6")

    engine = make_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO chats (id, title, created_at, last_activity_at) "
                    "VALUES ('c1', 't', 1.0, 1.0)"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO messages (id, chat_id, role, content, created_at) "
                    "VALUES ('m1', 'c1', 'assistant', 'old', 1.0)"
                )
            )
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    engine = make_engine(db_url)
    try:
        columns = {c["name"]: c for c in sa.inspect(engine).get_columns("messages")}
        assert columns["activity"]["nullable"] is True
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT activity FROM messages")).scalar_one() is None
    finally:
        engine.dispose()

    command.downgrade(config, "c6e8a0b2d4f6")
    engine = make_engine(db_url)
    try:
        assert "activity" not in {c["name"] for c in sa.inspect(engine).get_columns("messages")}
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    engine = make_engine(db_url)
    try:
        assert "activity" in {c["name"] for c in sa.inspect(engine).get_columns("messages")}
    finally:
        engine.dispose()
