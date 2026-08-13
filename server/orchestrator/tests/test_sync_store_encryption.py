# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The sync change-log payload is encrypted at rest (issue #370).

``sync_records.fields`` carries the same field values the REST tables hold (a
message's content, a project's instructions, a memory's text), so it gets the same
``EncryptedJSON`` envelope the sensitive columns got in issue #311, gated by the
same ``SOTTO_STORE_ENCRYPTION`` flag.

The tests mirror ``test_encrypted_store.py``: an encrypted round trip, ciphertext
on disk, plaintext when the flag is off, and a legacy plaintext row that still
reads once encryption is turned on. Two are specific to sync: the payload must be
plaintext by the time it is framed onto the ``sotto/sync/1`` wire (sync.md section
4.1 puts the crypto boundary below sync), and a tombstone must stay a null payload
rather than an envelope around ``null``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from orchestrator import crypto
from orchestrator.sync import Change
from orchestrator.sync_store import TOMBSTONE_HORIZON_MS, SyncStore, build_sync_store

CHAT_ID = "0190d3a0-1111-7000-8000-000000000001"
MESSAGE_ID = "0190d3a0-2222-7000-8000-000000000002"
MAC = "bb" * 32

SECRET = "the payload nobody else should read"


@pytest.fixture(autouse=True)
def _reset_crypto_state():
    yield
    crypto.reset_for_test()


def _key() -> bytes:
    return bytes(range(32))


def _chat() -> Change:
    """A chat upsert the message hangs off."""
    return Change(
        entity="chat",
        id=CHAT_ID,
        op="upsert",
        updated_at=1100,
        updated_by=MAC,
        fields={"project_id": None, "title": "Planning", "created_at": 1100},
    )


def _message(updated_at: int = 1200, content: str = SECRET) -> Change:
    """A message upsert whose content is the sensitive payload."""
    return Change(
        entity="message",
        id=MESSAGE_ID,
        op="upsert",
        updated_at=updated_at,
        updated_by=MAC,
        fields={
            "chat_id": CHAT_ID,
            "role": "assistant",
            "content": content,
            "created_at": 1200,
            "tool_calls": None,
            "tool_call_id": None,
        },
    )


def _seed(store: SyncStore) -> None:
    """Apply the chat and the message carrying the secret."""
    assert store.apply_change(_chat()).status == "applied"
    assert store.apply_change(_message()).status == "applied"


def test_round_trip_under_encryption(tmp_path) -> None:
    """A payload written under a key reads back unchanged from a reopened store."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db_url = f"sqlite+pysqlite:///{tmp_path / 'sync.db'}"
    store = build_sync_store(db_url)
    _seed(store)
    store.close()

    reopened = build_sync_store(db_url)
    stored = reopened.get(MESSAGE_ID)
    assert stored is not None
    assert stored.fields is not None
    assert stored.fields["content"] == SECRET
    reopened.close()


def test_wire_framing_sees_plaintext(tmp_path) -> None:
    """The payload is decrypted before it is framed onto the sotto/sync/1 wire.

    sync.md section 4.1 puts the encrypt/decrypt boundary at the store's column
    edge, below sync, so a pulled change carries plaintext fields exactly as it
    does with encryption off; the transport is already authenticated and
    encrypted and the phone mirror is plaintext by design.
    """
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    store = build_sync_store(f"sqlite+pysqlite:///{tmp_path / 'sync.db'}")
    _seed(store)

    pulled = [change for change in store.changes_since(0) if change.id == MESSAGE_ID]
    assert len(pulled) == 1
    assert pulled[0].to_wire()["fields"]["content"] == SECRET
    store.close()


def test_ciphertext_at_rest(tmp_path) -> None:
    """The payload must not appear anywhere in the database file."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "sync.db"
    store = build_sync_store(f"sqlite+pysqlite:///{db}")
    _seed(store)
    store.close()

    raw = db.read_bytes()
    assert SECRET.encode() not in raw
    assert b"Planning" not in raw
    # The envelope marker is what is on disk instead.
    assert crypto.ENVELOPE_PREFIX.encode() in raw


def test_plaintext_when_disabled(tmp_path) -> None:
    """With encryption off the column stores native JSON, exactly as before."""
    crypto.configure(enabled=False)
    db = tmp_path / "sync.db"
    store = build_sync_store(f"sqlite+pysqlite:///{db}")
    _seed(store)
    stored = store.get(MESSAGE_ID)
    assert stored is not None
    assert stored.fields is not None
    assert stored.fields["content"] == SECRET
    store.close()

    assert SECRET.encode() in db.read_bytes()


def test_legacy_plaintext_row_reads_when_encryption_on(tmp_path) -> None:
    """A row written before encryption was armed still reads afterwards.

    ``EncryptedJSON`` decrypts only envelope-marked values, so a pre-encryption
    plaintext payload is returned as-is while new writes are sealed.
    """
    db = tmp_path / "sync.db"
    db_url = f"sqlite+pysqlite:///{db}"
    crypto.configure(enabled=False)
    store = build_sync_store(db_url)
    _seed(store)
    store.close()

    crypto.configure(enabled=True)
    crypto.unlock(_key())
    reopened = build_sync_store(db_url)
    legacy = reopened.get(MESSAGE_ID)
    assert legacy is not None
    assert legacy.fields is not None
    assert legacy.fields["content"] == SECRET
    # A change applied now is sealed.
    assert (
        reopened.apply_change(_message(updated_at=1300, content="new secret")).status == "applied"
    )
    reopened.close()

    assert b"new secret" not in db.read_bytes()


def test_tombstone_payload_stays_null(tmp_path) -> None:
    """A delete clears the payload rather than sealing a null (sync.md section 9).

    Asserted against the stored column, not only against the rendered change:
    ``_to_change`` blanks the payload of any tombstone, so a change-level check
    alone would pass even if a delete had sealed an envelope around ``null``.
    """
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db = tmp_path / "sync.db"
    store = build_sync_store(f"sqlite+pysqlite:///{db}")
    _seed(store)
    deleted = Change(
        entity="message",
        id=MESSAGE_ID,
        op="delete",
        updated_at=1400,
        updated_by=MAC,
    )
    assert store.apply_change(deleted).status == "applied"

    tombstone = store.get(MESSAGE_ID)
    assert tombstone is not None
    assert tombstone.is_delete
    assert tombstone.fields is None
    store.close()

    assert _stored_payload(db, MESSAGE_ID) == "null"


def test_metadata_only_paths_do_not_need_the_key(tmp_path) -> None:
    """Decisions that never look inside a payload still work with no key held.

    Sealing the payload must not quietly make the session key a precondition for
    work that has no use for the plaintext: an upsert that wins LWW compares
    timestamps, a parent delete cascades by entity and id, and tombstone GC reads
    only the clock and the sequence. Decryption happens when the column is
    loaded, not when the attribute is read, so this holds only because the mapper
    defers it. The one comparison-path exception is a stale reply, which by
    contract carries the winning record's payload (sync.md section 5.4).
    """
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    store = build_sync_store(f"sqlite+pysqlite:///{tmp_path / 'sync.db'}")
    _seed(store)

    crypto.lock()
    # A chat delete cascades onto its live message without opening either payload.
    result = store.apply_change(
        Change(entity="chat", id=CHAT_ID, op="delete", updated_at=1500, updated_by=MAC)
    )
    assert result.status == "applied"
    assert [change.id for change in result.cascade] == [MESSAGE_ID]
    # The GC sweep is metadata-only too, so a locked store can still be collected.
    assert store.gc_tombstones(now_ms=1500 + TOMBSTONE_HORIZON_MS + 1) == 2
    assert store.head() == 4
    store.close()


def test_payload_read_fails_loud_when_locked(tmp_path) -> None:
    """Pulling a sealed payload with no key fails loud, never returns ciphertext."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    store = build_sync_store(f"sqlite+pysqlite:///{tmp_path / 'sync.db'}")
    _seed(store)

    crypto.lock()
    with pytest.raises(crypto.SessionKeyUnavailableError):
        store.changes_since(0)
    store.close()


def test_sealed_store_read_with_encryption_off_names_the_misconfiguration(tmp_path) -> None:
    """Turning encryption off over a sealed store fails with a legible error.

    ``EncryptedJSON`` returns the envelope verbatim when the flag is off (that is
    what keeps a legacy plaintext row readable), so the payload arrives as a
    string. The store must say what is wrong rather than fail deep inside
    ``dict()`` on an unreadable value.
    """
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    db_url = f"sqlite+pysqlite:///{tmp_path / 'sync.db'}"
    store = build_sync_store(db_url)
    _seed(store)
    store.close()

    crypto.reset_for_test()
    reopened = build_sync_store(db_url)
    with pytest.raises(ValueError, match="SOTTO_STORE_ENCRYPTION"):
        reopened.changes_since(0)
    reopened.close()


def _stored_payload(db: Path, record_id: str) -> str | None:
    """Return the raw ``sync_records.fields`` text for one id, bypassing the ORM."""
    with sqlite3.connect(db) as connection:
        row = connection.execute(
            "SELECT fields FROM sync_records WHERE id = ?", (record_id,)
        ).fetchone()
    return None if row is None else row[0]
