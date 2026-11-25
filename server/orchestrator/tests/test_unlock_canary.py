# SPDX-License-Identifier: AGPL-3.0-or-later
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
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from orchestrator import crypto, main, panic
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import Message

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


def test_sealed_sample_returns_an_envelope_that_only_the_sealing_key_opens(
    sql_store: SqlChatStore,
) -> None:
    _seal_a_message(sql_store, KEY_A)

    sample = sql_store.sealed_sample()

    assert sample is not None
    assert crypto.decrypt_with_key(KEY_A, sample)
    with pytest.raises(crypto.DecryptError):
        crypto.decrypt_with_key(KEY_B, sample)


def test_decrypt_with_key_does_not_hold_the_key() -> None:
    crypto.configure(enabled=True)
    crypto.unlock(KEY_A)
    token = crypto.encrypt("x")
    crypto.lock()

    assert crypto.decrypt_with_key(KEY_A, token) == "x"
    assert not crypto.is_unlocked()
