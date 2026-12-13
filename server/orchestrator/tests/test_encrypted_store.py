# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Encrypted store round-trip and at-rest tests (issue #311).

The sensitive columns (``messages.content``, ``tool_invocations.arguments``,
``projects.instructions``, ``permission_grants.granted``, ``chats.title``, which
holds words of the chat's first message once a turn titles it, #396, and the
project notes text in ``project_notes.content`` and ``chats.notes_block``) carry the
encrypted column types. With encryption on and a key held, a value round-trips through the
ORM unchanged while the bytes on disk are unreadable ciphertext. With encryption
off, the columns behave exactly as before (plaintext, native JSON).
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session

from orchestrator import crypto
from orchestrator.models import (
    Base,
    Chat,
    Message,
    PermissionGrant,
    Project,
    ProjectNote,
    ToolInvocation,
)


@pytest.fixture(autouse=True)
def _reset_crypto_state():
    yield
    crypto.reset_for_test()


def _key() -> bytes:
    return bytes(range(32))


def _seed_all(session: Session) -> None:
    """Insert one row into each of the encrypted-column tables."""
    session.add(
        Project(
            id="p1",
            name="Proj",
            instructions="secret system prompt",
            tool_overrides={},
            created_at=time.time(),
        )
    )
    session.add(
        Chat(
            id="c1",
            project_id="p1",
            title="my secret chat title",
            created_at=time.time(),
            notes_block="## Project notes\n- the frozen secret note",
        )
    )
    session.add(
        ProjectNote(
            id="n1",
            project_id="p1",
            chat_id="c1",
            content="the launch moves to a secret date",
            created_at=time.time(),
            updated_at=time.time(),
            owner_edited=False,
            deleted=False,
        )
    )
    session.add(
        Message(
            id="m1", chat_id="c1", role="user", content="my secret message", created_at=time.time()
        )
    )
    session.add(
        Message(
            id="m2",
            chat_id="c1",
            role="assistant",
            content="the reply",
            created_at=time.time(),
            activity=[{"id": "tool_0_0", "kind": "tool", "label": "Searched for secret query"}],
        )
    )
    session.add(
        ToolInvocation(
            id="ti1",
            chat_id="c1",
            tool_name="send_sms",
            risk="high",
            executor="device",
            arguments={"to": "+15551234567", "body": "confidential"},
            requires_confirmation=True,
            status="ok",
            created_at=time.time(),
        )
    )
    session.add(
        PermissionGrant(
            id="pg1",
            peer_id="peer",
            granted=["send_sms", "read_calendar"],
            shizuku=True,
            created_at=time.time(),
        )
    )
    session.commit()


def test_round_trip_under_encryption(tmp_path) -> None:
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        _seed_all(s)
    with Session(engine) as s:
        assert s.get(Message, "m1").content == "my secret message"
        assert s.get(Project, "p1").instructions == "secret system prompt"
        assert s.get(Chat, "c1").title == "my secret chat title"
        assert s.get(Chat, "c1").notes_block == "## Project notes\n- the frozen secret note"
        assert s.get(ProjectNote, "n1").content == "the launch moves to a secret date"
        assert s.get(ToolInvocation, "ti1").arguments == {
            "to": "+15551234567",
            "body": "confidential",
        }
        assert s.get(PermissionGrant, "pg1").granted == ["send_sms", "read_calendar"]


def test_ciphertext_at_rest(tmp_path) -> None:
    """The plaintext must not appear anywhere in the database file."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        _seed_all(s)
    engine.dispose()
    raw = db.read_bytes()
    for secret in (
        b"my secret message",
        b"secret system prompt",
        b"my secret chat title",
        b"+15551234567",
        b"confidential",
        b"read_calendar",
    ):
        assert secret not in raw, f"{secret!r} leaked to disk in plaintext"


def test_notes_ciphertext_at_rest(tmp_path) -> None:
    """A note's text and a chat's frozen notes block never reach disk in plaintext."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        _seed_all(s)
    engine.dispose()
    raw = db.read_bytes()
    for secret in (b"the launch moves to a secret date", b"the frozen secret note"):
        assert secret not in raw, f"{secret!r} leaked to disk in plaintext"


def test_plaintext_when_disabled(tmp_path) -> None:
    """With encryption off, values are stored as plaintext (backward compatible)."""
    crypto.configure(enabled=False)
    db = tmp_path / "plain.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        _seed_all(s)
    with Session(engine) as s:
        assert s.get(Message, "m1").content == "my secret message"
        assert s.get(ToolInvocation, "ti1").arguments == {
            "to": "+15551234567",
            "body": "confidential",
        }
    engine.dispose()
    assert b"my secret message" in db.read_bytes()


def test_read_fails_loud_when_locked(tmp_path) -> None:
    """A row written under a key cannot be read after a lock (fail loud, not silent)."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        _seed_all(s)
    crypto.lock()
    with pytest.raises(crypto.SessionKeyUnavailableError), Session(engine) as s:
        _ = s.get(Message, "m1").content


def test_write_fails_loud_when_locked(tmp_path) -> None:
    crypto.configure(enabled=True)
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    # SQLAlchemy wraps a bind-time error in a StatementError; the load-bearing fact
    # is that the write is refused (never silently persisted as plaintext), and the
    # cause is the fail-loud session-key error.
    with pytest.raises(StatementError) as excinfo, Session(engine) as s:
        s.add(Message(id="m1", chat_id="c1", role="user", content="x", created_at=time.time()))
        s.flush()
    assert isinstance(excinfo.value.orig, crypto.SessionKeyUnavailableError)


def test_nullable_encrypted_columns_pass_none(tmp_path) -> None:
    """A null instructions / arguments stays null under encryption (no envelope)."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(
            Project(id="p1", name="P", instructions=None, tool_overrides={}, created_at=time.time())
        )
        s.add(Chat(id="c1", project_id="p1", title=None, created_at=time.time()))
        s.add(
            ToolInvocation(
                id="ti1",
                chat_id="c1",
                tool_name="battery",
                risk="low",
                executor="device",
                arguments=None,
                requires_confirmation=False,
                status="ok",
                created_at=time.time(),
            )
        )
        s.commit()
    with Session(engine) as s:
        assert s.get(Project, "p1").instructions is None
        assert s.get(ToolInvocation, "ti1").arguments is None


def test_legacy_plaintext_row_reads_when_encryption_on(tmp_path) -> None:
    """A pre-encryption plaintext row still reads after encryption is enabled.

    The column types decrypt only values carrying the envelope marker, so a legacy
    plaintext row (written before the operator turned encryption on) is returned
    as-is rather than failing. New writes are encrypted; re-keying is an operator
    migration that bumps the sync epoch (epic #309).
    """
    crypto.configure(enabled=False)
    db = tmp_path / "mixed.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Chat(id="c1", project_id=None, title=None, created_at=time.time()))
        s.add(
            Message(
                id="m1",
                chat_id="c1",
                role="user",
                content="legacy plaintext",
                created_at=time.time(),
            )
        )
        s.commit()
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    with Session(engine) as s:
        assert s.get(Message, "m1").content == "legacy plaintext"
        # A new row written now is encrypted.
        s.add(
            Message(
                id="m2", chat_id="c1", role="user", content="new secret", created_at=time.time()
            )
        )
        s.commit()
    engine.dispose()
    assert b"new secret" not in db.read_bytes()


def test_plaintext_starting_with_marker_reads_verbatim_when_disabled(tmp_path) -> None:
    """A message that literally begins with the envelope marker is not misread.

    With encryption off, the read path must not mistake attacker- or user-supplied
    plaintext that starts with ``sotto:enc:v1:`` for ciphertext and try to decrypt it
    (that would raise and break the read). It is returned verbatim.
    """
    crypto.configure(enabled=False)
    hostile = crypto.ENVELOPE_PREFIX + "not actually ciphertext"
    db = tmp_path / "collide.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Chat(id="c1", project_id=None, title=None, created_at=time.time()))
        s.add(Message(id="m1", chat_id="c1", role="user", content=hostile, created_at=time.time()))
        s.commit()
    with Session(engine) as s:
        assert s.get(Message, "m1").content == hostile


def test_marker_prefixed_plaintext_round_trips_under_encryption(tmp_path) -> None:
    """Under encryption, marker-prefixed content is wrapped on write, so it round-trips.

    Every value written under an unlocked key is sealed, so a genuine envelope always
    decrypts back to the original even when the plaintext itself starts with the marker.
    """
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    hostile = crypto.ENVELOPE_PREFIX + "looks like an envelope but is not"
    db = tmp_path / "collide_enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Chat(id="c1", project_id=None, title=None, created_at=time.time()))
        s.add(Message(id="m1", chat_id="c1", role="user", content=hostile, created_at=time.time()))
        s.commit()
    with Session(engine) as s:
        assert s.get(Message, "m1").content == hostile


def test_activity_is_ciphertext_at_rest_when_encryption_is_on(tmp_path) -> None:
    """A message's activity list never reaches disk in plaintext, and round-trips."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "enc.db"
    engine = create_engine(f"sqlite+pysqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        _seed_all(s)
    with Session(engine) as s:
        assert s.get(Message, "m2").activity == [
            {"id": "tool_0_0", "kind": "tool", "label": "Searched for secret query"}
        ]
    engine.dispose()
    assert b"Searched for secret query" not in db.read_bytes()
