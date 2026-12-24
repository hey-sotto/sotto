# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Unlock-time store key mismatch detection (issue #372, step 1, Mac half).

``POST /v1/unlock`` proves the offered key against a sealed canary in the chat store
before it holds the key or clears the lock. A wrong key is ``409 key_mismatch`` and
leaves the process locked. A store with no canary adopts one, but only after the key
opens a real sealed row (or the store holds none). Every store here is a throwaway
under ``tmp_path``.
"""

from __future__ import annotations

import base64
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from orchestrator import crypto, main, panic, unlock_check
from orchestrator import sql_store as sql_store_module
from orchestrator.models import Chat as ChatRow
from orchestrator.models import PermissionGrant, SyncRecord, ToolInvocation
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import Message, TurnToolCall

KEY_A = bytes(range(32))
KEY_B = bytes(reversed(range(32)))


def _b64(key: bytes) -> str:
    return base64.b64encode(key).decode("ascii")


@pytest.fixture
def sql_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SqlChatStore]:
    """A throwaway SQLite store wired in as the process store."""
    fresh = build_store(f"sqlite+pysqlite:///{tmp_path / 'canary.db'}")
    assert isinstance(fresh, SqlChatStore)
    monkeypatch.setattr(main, "store", fresh)
    monkeypatch.setattr(main, "_default_project_id", None)
    yield fresh
    fresh.close()


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Replace the panic callbacks and the acceptor resume with counters."""
    counts = {"epoch": 0, "resume": 0}

    def bump() -> str:
        counts["epoch"] += 1
        return "epoch"

    def resume() -> None:
        counts["resume"] += 1

    monkeypatch.setattr(panic, "_epoch_bumpers", [bump])
    monkeypatch.setattr(panic, "_closers", [])
    monkeypatch.setattr(main, "_resume_sync_acceptor", resume)
    return counts


@pytest.fixture(autouse=True)
def _clean_state() -> Iterator[None]:
    yield
    crypto.reset_for_test()
    panic._locked = False


def _lock_with_encryption() -> None:
    """Enable encryption and take the locked, keyless posture of a fresh boot."""
    crypto.configure(enabled=True)
    crypto.lock()
    panic._locked = True


async def _unlock(client: httpx.AsyncClient, key: bytes) -> httpx.Response:
    return await client.post("/v1/unlock", json={"key": _b64(key)})


def _seal_a_message(store: SqlChatStore, key: bytes) -> None:
    """Write one sealed message under ``key``, then drop the key."""
    crypto.configure(enabled=True)
    crypto.unlock(key)
    chat = store.create_chat(title="sealed title")
    store.append_message(chat.id, Message(role="user", content="sealed body"))
    crypto.lock()


async def _assert_still_locked(client: httpx.AsyncClient, probes: dict[str, int]) -> None:
    assert panic.is_locked()
    assert not crypto.is_unlocked()
    assert probes["epoch"] == 0
    assert probes["resume"] == 0
    ready = await client.get("/health/ready")
    assert ready.status_code == 503
    assert ready.json()["error"]["code"] == "orchestrator_locked"
    assert (await client.get("/v1/projects")).status_code == 503


async def test_first_unlock_on_an_empty_store_writes_the_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _lock_with_encryption()

    response = await _unlock(client, KEY_A)

    assert response.status_code == 200
    assert response.json() == {"status": "unlocked"}
    envelope = sql_store.read_canary()
    assert envelope is not None
    assert crypto.is_envelope(envelope)
    assert crypto.decrypt(envelope) == crypto.CANARY_PLAINTEXT
    assert probes["epoch"] == 1


async def test_right_key_unlocks_again_against_the_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _lock_with_encryption()
    assert (await _unlock(client, KEY_A)).status_code == 200
    first = sql_store.read_canary()
    panic.lock()
    assert (await _unlock(client, KEY_A)).status_code == 200
    assert sql_store.read_canary() == first


async def test_wrong_key_against_the_canary_is_key_mismatch(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _lock_with_encryption()
    assert (await _unlock(client, KEY_A)).status_code == 200
    panic.lock()
    probes["epoch"] = 0
    probes["resume"] = 0

    response = await _unlock(client, KEY_B)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "key_mismatch"
    assert error["param"] == "key"
    assert _b64(KEY_B) not in response.text
    assert "sotto:enc" not in response.text
    await _assert_still_locked(client, probes)


async def test_wrong_key_against_sealed_rows_without_a_canary_writes_none(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seal_a_message(sql_store, KEY_A)
    _lock_with_encryption()

    response = await _unlock(client, KEY_B)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert sql_store.read_canary() is None
    await _assert_still_locked(client, probes)


async def test_right_key_adopts_an_existing_store(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seal_a_message(sql_store, KEY_A)
    _lock_with_encryption()

    response = await _unlock(client, KEY_A)

    assert response.status_code == 200
    envelope = sql_store.read_canary()
    assert envelope is not None
    assert crypto.decrypt(envelope) == crypto.CANARY_PLAINTEXT


async def test_a_racing_unlock_with_another_key_cannot_replace_the_canary(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another unlock wrote its canary between this one's read and its write."""
    crypto.unlock(KEY_A)
    winner = crypto.encrypt(crypto.CANARY_PLAINTEXT)
    crypto.lock()
    _lock_with_encryption()
    real_read = sql_store.read_canary
    calls = {"n": 0}

    def read_once_empty() -> str | None:
        calls["n"] += 1
        if calls["n"] == 1:
            sql_store.write_canary(winner)
            return None
        return real_read()

    monkeypatch.setattr(sql_store, "read_canary", read_once_empty)

    response = await _unlock(client, KEY_B)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert real_read() == winner
    await _assert_still_locked(client, probes)


async def test_a_failed_canary_write_keeps_the_process_locked(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _lock_with_encryption()

    def boom(_envelope: str) -> bool:
        raise RuntimeError("disk full")

    monkeypatch.setattr(sql_store, "write_canary", boom)
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as quiet:
        response = await _unlock(quiet, KEY_A)

    assert response.status_code >= 500
    await _assert_still_locked(client, probes)


async def test_encryption_off_unlock_touches_no_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    panic._locked = True

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 200
    assert sql_store.read_canary() is None


async def test_encryption_off_with_a_key_touches_no_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    panic._locked = True

    response = await _unlock(client, KEY_A)

    assert response.status_code == 200
    assert sql_store.read_canary() is None


def test_no_route_exposes_the_canary() -> None:
    paths = [getattr(route, "path", "") for route in main.app.routes]
    assert not [p for p in paths if "canary" in p]


def test_sealed_samples_open_only_under_the_sealing_key(sql_store: SqlChatStore) -> None:
    _seal_a_message(sql_store, KEY_A)

    samples = sql_store.sealed_samples()

    assert samples
    for sample in samples:
        assert crypto.decrypt_with_key(KEY_A, sample)
        with pytest.raises(crypto.DecryptError):
            crypto.decrypt_with_key(KEY_B, sample)


# --- The adopt-path proof reads every sealed column, newest first (review F1 to F4) -----


def _seal_chat(store: SqlChatStore, key: bytes, title: str = "t") -> None:
    """Add a chat and a message sealed under ``key``, then drop the key."""
    time.sleep(0.01)  # created_at orders the samples, so keep rows apart
    crypto.configure(enabled=True)
    crypto.unlock(key)
    chat = store.create_chat(title=title)
    store.append_message(chat.id, Message(role="user", content="body " + title))
    crypto.reset_for_test()


def _seal_grant(store: SqlChatStore, key: bytes) -> None:
    """Add an audit-side permission grant (an EncryptedJSON column) sealed under ``key``."""
    crypto.configure(enabled=True)
    crypto.unlock(key)
    with store._session_factory() as session:
        session.add(
            PermissionGrant(
                id=str(uuid.uuid4()), peer_id=None, granted=["a"], shizuku=False, created_at=1.0
            )
        )
        session.commit()
    crypto.reset_for_test()


def _prove(store: SqlChatStore, key: bytes) -> None:
    crypto.configure(enabled=True)
    unlock_check.prove_offered_key(store, key)


def test_a_newer_key_adopts_a_store_with_older_rows_under_another_key(
    sql_store: SqlChatStore, caplog: pytest.LogCaptureFixture
) -> None:
    _seal_chat(sql_store, KEY_A, "old")
    _seal_chat(sql_store, KEY_B, "new")

    with caplog.at_level("WARNING"):
        _prove(sql_store, KEY_B)

    envelope = sql_store.read_canary()
    assert envelope is not None
    assert crypto.decrypt_with_key(KEY_B, envelope) == crypto.CANARY_PLAINTEXT
    assert "did not open" in caplog.text
    assert "body" not in caplog.text


def test_a_store_sealed_only_under_one_key_refuses_another(sql_store: SqlChatStore) -> None:
    _seal_chat(sql_store, KEY_A)

    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_B)
    assert sql_store.read_canary() is None


def test_a_store_with_only_audit_side_sealed_rows_refuses_a_wrong_key(
    sql_store: SqlChatStore,
) -> None:
    _seal_grant(sql_store, KEY_A)

    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_B)
    assert sql_store.read_canary() is None
    _prove(sql_store, KEY_A)
    assert sql_store.read_canary() is not None


def test_a_stray_uppercase_envelope_lookalike_is_never_evidence(
    sql_store: SqlChatStore,
) -> None:
    chat = sql_store.create_chat(title="plain")
    sql_store.append_message(chat.id, Message(role="user", content="SOTTO:ENC:V1:hello"))
    sql_store.append_message(chat.id, Message(role="user", content="sotto:enc:v1:hello"))
    assert sql_store.sealed_samples() == []

    _prove(sql_store, KEY_A)

    assert sql_store.read_canary() is not None


def test_a_stray_row_beside_a_real_one_does_not_refuse_the_right_key(
    sql_store: SqlChatStore,
) -> None:
    chat = sql_store.create_chat(title="plain")
    sql_store.append_message(chat.id, Message(role="user", content="sotto:enc:v1:hello"))
    _seal_chat(sql_store, KEY_A)

    _prove(sql_store, KEY_A)

    with pytest.raises(unlock_check.KeyMismatchError):
        unlock_check.prove_offered_key(sql_store, KEY_B)


def test_an_empty_store_adopts(sql_store: SqlChatStore) -> None:
    _prove(sql_store, KEY_A)
    assert sql_store.read_canary() is not None


def test_a_damaged_canary_falls_back_to_the_sealed_row_proof(sql_store: SqlChatStore) -> None:
    _seal_chat(sql_store, KEY_A)
    sql_store.write_canary("not an envelope")

    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_B)
    assert sql_store.read_canary() == "not an envelope"

    _prove(sql_store, KEY_A)

    repaired = sql_store.read_canary()
    assert repaired is not None
    assert crypto.decrypt_with_key(KEY_A, repaired) == crypto.CANARY_PLAINTEXT


def test_a_well_formed_canary_that_does_not_open_is_still_a_mismatch(
    sql_store: SqlChatStore,
) -> None:
    sql_store.write_canary(crypto.encrypt_with_key(KEY_A, crypto.CANARY_PLAINTEXT))
    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_B)


def test_a_corrupted_canary_body_does_not_refuse_a_key_that_opens_the_store(
    sql_store: SqlChatStore,
) -> None:
    _seal_chat(sql_store, KEY_A)
    good = crypto.encrypt_with_key(KEY_A, crypto.CANARY_PLAINTEXT)
    prefix = crypto.ENVELOPE_PREFIX
    blob = bytearray(base64.b64decode(good[len(prefix) :]))
    blob[-1] ^= 0x01
    corrupted = prefix + base64.b64encode(bytes(blob)).decode("ascii")
    assert crypto.is_well_formed_envelope(corrupted)
    sql_store.write_canary(corrupted)

    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_B)
    assert sql_store.read_canary() == corrupted

    _prove(sql_store, KEY_A)

    repaired = sql_store.read_canary()
    assert repaired is not None
    assert crypto.decrypt_with_key(KEY_A, repaired) == crypto.CANARY_PLAINTEXT


def test_racing_unlocks_on_a_damaged_canary_cannot_leave_a_refused_keys_canary(
    sql_store: SqlChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlock B read the damaged canary, then unlock A repaired it, before B wrote."""
    sql_store.write_canary("damaged")
    crypto.configure(enabled=True)
    real_samples = sql_store.sealed_samples
    raced = {"done": False}

    def samples_then_let_a_win() -> list[str]:
        found = real_samples()
        if not raced["done"]:
            raced["done"] = True
            unlock_check.prove_offered_key(sql_store, KEY_A)  # A completes inside B's window
        return found

    monkeypatch.setattr(sql_store, "sealed_samples", samples_then_let_a_win)

    with pytest.raises(unlock_check.KeyMismatchError):
        unlock_check.prove_offered_key(sql_store, KEY_B)

    final = sql_store.read_canary()
    assert final is not None
    assert crypto.decrypt_with_key(KEY_A, final) == crypto.CANARY_PLAINTEXT
    with pytest.raises(crypto.DecryptError):
        crypto.decrypt_with_key(KEY_B, final)


def test_the_newest_samples_win_past_the_per_column_bound(sql_store: SqlChatStore) -> None:
    for n in range(12):
        _seal_chat(sql_store, KEY_A, f"old{n}")
    for n in range(3):
        _seal_chat(sql_store, KEY_B, f"new{n}")

    _prove(sql_store, KEY_B)

    envelope = sql_store.read_canary()
    assert envelope is not None
    assert crypto.decrypt_with_key(KEY_B, envelope) == crypto.CANARY_PLAINTEXT


def test_the_sample_read_is_bounded_per_column(sql_store: SqlChatStore) -> None:
    for n in range(20):
        _seal_chat(sql_store, KEY_A, f"c{n}")

    samples = sql_store.sealed_samples()

    # chats.title and messages.content each give the newest 8 and the oldest 4, no more.
    assert len(samples) == 24


def test_a_small_store_is_sampled_once_per_row(sql_store: SqlChatStore) -> None:
    for n in range(3):
        _seal_chat(sql_store, KEY_A, f"c{n}")

    samples = sql_store.sealed_samples()

    # The newest and oldest windows overlap on a small table: no row is listed twice.
    assert len(samples) == 6
    assert len(set(samples)) == 6


def test_the_oldest_rows_are_sampled_beside_the_newest(sql_store: SqlChatStore) -> None:
    _seal_chat(sql_store, KEY_A, "oldest")
    for n in range(10):
        _seal_chat(sql_store, KEY_B, f"new{n}")

    samples = sql_store.sealed_samples()

    assert any(_opens_under(KEY_A, sample) for sample in samples)
    assert any(_opens_under(KEY_B, sample) for sample in samples)


def _opens_under(key: bytes, envelope: str) -> bool:
    try:
        crypto.decrypt_with_key(key, envelope)
    except crypto.DecryptError:
        return False
    return True


def _seed_project_instructions(store: SqlChatStore) -> None:
    store.create_project("p", instructions="sealed instructions")


def _seed_chat_title(store: SqlChatStore) -> None:
    store.create_chat(title="sealed title")


def _seed_notes_block(store: SqlChatStore) -> None:
    chat = store.create_chat(title=None)
    with store._session_factory() as session:
        session.get(ChatRow, chat.id).notes_block = "sealed block"  # type: ignore[union-attr]
        session.commit()


def _seed_project_note(store: SqlChatStore) -> None:
    project = store.create_project("p")
    store.add_note(project.id, None, "sealed note")


def _seed_tool_arguments(store: SqlChatStore) -> None:
    with store._session_factory() as session:
        session.add(
            ToolInvocation(
                id=str(uuid.uuid4()),
                tool_name="send_sms",
                risk="high",
                executor="phone",
                arguments={"to": "x"},
                requires_confirmation=True,
                status="done",
                created_at=1.0,
            )
        )
        session.commit()


def _seed_turn_tool_outcome(store: SqlChatStore) -> None:
    chat = store.create_chat(title="plain")
    store.put_turn_tool_call(
        chat.id, "01JCANARY00000000000000001", 0, TurnToolCall("send_sms", {"to": "x"}, "ok")
    )


def _seed_sync_fields(store: SqlChatStore) -> None:
    with store._session_factory() as session:
        session.add(
            SyncRecord(
                id="chat:1",
                entity="chat",
                deleted=False,
                updated_at=1,
                updated_by="peer",
                seq=1,
                fields={"title": "sealed"},
            )
        )
        session.commit()


_COLUMN_SEEDS = {
    "projects.instructions": _seed_project_instructions,
    "chats.title": _seed_chat_title,
    "chats.notes_block": _seed_notes_block,
    "project_notes.content": _seed_project_note,
    "tool_invocations.arguments": _seed_tool_arguments,
    "permission_grants.granted": _seal_grant,
    "sync_records.fields": _seed_sync_fields,
    "turn_tool_calls.outcome": _seed_turn_tool_outcome,
}


@pytest.mark.parametrize("column", sorted(_COLUMN_SEEDS))
def test_a_store_sealed_only_in_one_column_proves_the_key_through_it(
    sql_store: SqlChatStore, column: str
) -> None:
    crypto.configure(enabled=True)
    crypto.unlock(KEY_A)
    seed = _COLUMN_SEEDS[column]
    if seed is _seal_grant:
        crypto.reset_for_test()
        _seal_grant(sql_store, KEY_A)
    else:
        seed(sql_store)
        crypto.reset_for_test()
    assert sql_store.sealed_samples(), column

    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_B)
    assert sql_store.read_canary() is None

    _prove(sql_store, KEY_A)
    assert sql_store.read_canary() is not None


def test_every_sealed_column_is_probed() -> None:
    """A new EncryptedText or EncryptedJSON column must reach the unlock proof."""
    from sqlalchemy.orm import class_mapper

    from orchestrator import models
    from orchestrator.encrypted_types import EncryptedJSON, EncryptedText

    declared = {
        f"{mapper.local_table.name}.{column.name}"
        for mapper in models.Base.registry.mappers
        for column in class_mapper(mapper.class_).local_table.columns
        if isinstance(column.type, EncryptedText | EncryptedJSON)
    }
    probed = {f"{c.table.name}.{c.name}" for c in sql_store_module.sealed_columns()}

    assert probed == declared
    # Pinned so adding a sealed column forces a look at this list (and its row ordering).
    assert probed == {
        "projects.instructions",
        "chats.title",
        "chats.notes_block",
        "project_notes.content",
        "messages.content",
        "messages.activity",
        "tool_invocations.arguments",
        "memory.content",
        "sync_records.fields",
        "permission_grants.granted",
        "peer_caps.caps",
        "turn_tool_calls.outcome",
    }


def test_decrypt_with_key_does_not_hold_the_key() -> None:
    crypto.configure(enabled=True)
    crypto.unlock(KEY_A)
    token = crypto.encrypt("x")
    crypto.lock()

    assert crypto.decrypt_with_key(KEY_A, token) == "x"
    assert not crypto.is_unlocked()


def test_a_mixed_store_is_decided_by_its_canary_not_by_one_open_row(
    sql_store: SqlChatStore,
) -> None:
    _seal_chat(sql_store, KEY_A, "retired")
    _seal_chat(sql_store, KEY_B, "current")
    canary = crypto.encrypt_with_key(KEY_B, crypto.CANARY_PLAINTEXT)
    sql_store.write_canary(canary)

    with pytest.raises(unlock_check.KeyMismatchError):
        _prove(sql_store, KEY_A)
    assert sql_store.read_canary() == canary

    _prove(sql_store, KEY_B)
