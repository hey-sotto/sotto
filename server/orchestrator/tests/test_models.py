# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Schema-level tests for the declarative models and the built database.

These assert that the SQLAlchemy metadata in ``orchestrator.models`` matches the
data-and-rest spec section 7.2 and that the schema Alembic actually builds on
SQLite carries the same tables, columns, indexes, and foreign keys.
"""

from __future__ import annotations

import pytest
from sqlalchemy import MetaData, create_engine, inspect

from migration_helpers import upgrade_head
from orchestrator.models import Base

# The expected column names per table, straight from spec section 7.2.
EXPECTED_COLUMNS = {
    "projects": {"id", "name", "instructions", "tool_overrides", "memory_overrides", "created_at"},
    "chats": {
        "id",
        "project_id",
        "title",
        "created_at",
        "origin",
        "hidden",
        "pinned",
        "shared",
        "last_activity_at",
        "user_turns",
        "notes_block",
        "notes_session_at",
        "notes_watermark",
    },
    "messages": {
        "id",
        "chat_id",
        "role",
        "content",
        "created_at",
        "turn_id",
        "finish_reason",
        "activity",
    },
    "project_notes": {
        "id",
        "project_id",
        "chat_id",
        "content",
        "created_at",
        "updated_at",
        "owner_edited",
        "deleted",
    },
}


def test_metadata_naming_convention() -> None:
    """Base.metadata carries the exact naming convention from spec 7.2."""
    assert Base.metadata.naming_convention == {
        "ix": "ix_%(column_0_label)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }


@pytest.fixture
def reflected_metadata(tmp_path, monkeypatch: pytest.MonkeyPatch) -> MetaData:
    """Build the schema on a fresh SQLite file via Alembic and reflect it."""
    db_path = tmp_path / "reflect.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    upgrade_head(db_url)

    engine = create_engine(db_url)
    metadata = MetaData()
    metadata.reflect(bind=engine)
    engine.dispose()
    return metadata


def test_tables_and_columns_match_spec(reflected_metadata: MetaData) -> None:
    """The built SQLite schema has the chat tables and their spec columns."""
    tables = set(reflected_metadata.tables)
    assert {"projects", "chats", "messages", "project_notes"} <= tables

    for table_name, expected in EXPECTED_COLUMNS.items():
        actual = {column.name for column in reflected_metadata.tables[table_name].columns}
        assert actual == expected, table_name


def test_indexes_and_foreign_keys_present(reflected_metadata: MetaData) -> None:
    """Both composite indexes and both foreign keys are present in the schema."""
    messages = reflected_metadata.tables["messages"]
    chats = reflected_metadata.tables["chats"]

    # Foreign keys: messages.chat_id -> chats.id (non-null), chats.project_id ->
    # projects.id (nullable).
    message_fk = next(iter(messages.foreign_keys))
    assert message_fk.column.table.name == "chats"
    assert message_fk.parent.name == "chat_id"
    assert messages.c.chat_id.nullable is False

    chat_fk = next(iter(chats.foreign_keys))
    assert chat_fk.column.table.name == "projects"
    assert chat_fk.parent.name == "project_id"
    assert chats.c.project_id.nullable is True

    # Composite indexes for the chronological and filtered list queries.
    message_index_cols = {tuple(idx.columns.keys()) for idx in messages.indexes}
    assert ("chat_id", "created_at", "id") in message_index_cols

    # Chats list by last activity, filtered by project or by hidden.
    chat_index_cols = {tuple(idx.columns.keys()) for idx in chats.indexes}
    assert ("project_id", "last_activity_at", "id") in chat_index_cols
    assert ("hidden", "last_activity_at", "id") in chat_index_cols

    # Project notes: both owners are foreign keys, the source chat is optional.
    notes = reflected_metadata.tables["project_notes"]
    note_fks = {(fk.parent.name, fk.column.table.name) for fk in notes.foreign_keys}
    assert note_fks == {("project_id", "projects"), ("chat_id", "chats")}
    assert notes.c.project_id.nullable is False
    assert notes.c.chat_id.nullable is True
    note_index_cols = {tuple(idx.columns.keys()) for idx in notes.indexes}
    assert ("project_id", "created_at") in note_index_cols


def test_column_types_are_dialect_neutral() -> None:
    """The ORM column types match spec 7.2 (String(36), Float, JSON, Text)."""
    inspector_types = {
        ("projects", "id"): "VARCHAR(36)",
        ("chats", "project_id"): "VARCHAR(36)",
        ("messages", "chat_id"): "VARCHAR(36)",
    }
    for (table_name, column_name), expected in inspector_types.items():
        column = Base.metadata.tables[table_name].columns[column_name]
        assert str(column.type) == expected

    assert str(Base.metadata.tables["projects"].columns["created_at"].type) == "FLOAT"
    assert str(Base.metadata.tables["projects"].columns["tool_overrides"].type) == "JSON"


def test_no_create_all_on_engine_metadata(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reflected schema includes the Alembic version table, proving the build
    path is migrations rather than ``Base.metadata.create_all``."""
    db_path = tmp_path / "version.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    upgrade_head(db_url)

    engine = create_engine(db_url)
    table_names = set(inspect(engine).get_table_names())
    engine.dispose()
    assert "alembic_version" in table_names
