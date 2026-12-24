# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Store key rotation with a verified re-encrypt (issue #468, Mac half).

``POST /v1/rotate-key`` rewrites every sealed column under a new key in one
transaction and verifies it before the commit. Every store here is a throwaway under
``tmp_path``; no test touches a real data directory, a real store or a backup script.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Text, cast, select, text

from orchestrator import crypto, key_rotation, main, panic, unlock_check
from orchestrator import sql_store as sql_store_module
from orchestrator.models import Chat as ChatRow
from orchestrator.models import Memory, PermissionGrant, SyncRecord, ToolInvocation
from orchestrator.models import PeerCaps as PeerCapsRow
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import InMemoryChatStore, Message, TurnToolCall

OLD = bytes(range(32))
NEW = bytes(reversed(range(32)))
OTHER = bytes([7]) * 32


def _b64(key: bytes) -> str:
    return base64.b64encode(key).decode("ascii")


@pytest.fixture
def sql_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SqlChatStore]:
    """A throwaway SQLite store wired in as the process store."""
    fresh = build_store(f"sqlite+pysqlite:///{tmp_path / 'rot.db'}")
    assert isinstance(fresh, SqlChatStore)
    monkeypatch.setattr(main, "store", fresh)
    monkeypatch.setattr(main, "_default_project_id", None)
    yield fresh
    fresh.close()


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Replace the panic callbacks and the acceptor hooks with counters."""
    counts = {"epoch": 0, "resume": 0, "pause": 0}

    def bump() -> str:
        counts["epoch"] += 1
        return "epoch"

    def resume() -> None:
        counts["resume"] += 1

    def pause() -> None:
        counts["pause"] += 1

    monkeypatch.setattr(panic, "_epoch_bumpers", [bump])
    monkeypatch.setattr(panic, "_closers", [])
    monkeypatch.setattr(main, "_resume_sync_acceptor", resume)
    monkeypatch.setattr(main, "_pause_sync_acceptor", pause)
    return counts


@pytest.fixture(autouse=True)
def _clean_state() -> Iterator[None]:
    key_rotation.reset_for_test()
    yield
    crypto.reset_for_test()
    panic._locked = False
    key_rotation.reset_for_test()


def _seed_all(store: SqlChatStore, key: bytes) -> None:
    """Seal one row in each of the twelve sealed columns under ``key``, hold it, add a canary."""
    crypto.configure(enabled=True)
    crypto.unlock(key)
    project = store.create_project("p", instructions="sealed instructions")
    chat = store.create_chat(project_id=project.id, title="sealed title")
    store.append_message(chat.id, Message(role="user", content="sealed body"))
    store.append_message(
        chat.id,
        Message(
            role="assistant",
            content="sealed reply",
            activity=[{"id": "served", "kind": "served", "state": "done", "label": "sealed"}],
        ),
    )
    store.add_note(project.id, None, "sealed note")
    store.put_turn_tool_call(
        chat.id, "01JROTATE00000000000000001", 0, TurnToolCall("send_sms", {"to": "x"}, "ok")
    )
    with store._session_factory() as session:
        session.get(ChatRow, chat.id).notes_block = "sealed block"  # type: ignore[union-attr]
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
        session.add(
            PermissionGrant(
                id=str(uuid.uuid4()), peer_id=None, granted=["a"], shizuku=False, created_at=1.0
            )
        )
        session.add(PeerCapsRow(peer_id="peer-a", caps={"granted": ["alarms"]}, updated_at=1.0))
        session.add(
            Memory(
                id=str(uuid.uuid4()),
                scope="global",
                content="sealed memory",
                source="user",
                embedding_model="m",
                created_at=1.0,
                updated_at=1.0,
                use_count=0,
                pinned=False,
            )
        )
        session.commit()
    assert store.write_canary(crypto.encrypt_with_key(key, crypto.CANARY_PLAINTEXT))


def _raw(store: SqlChatStore) -> dict[str, list[tuple[Any, ...]]]:
    """Every sealed column's stored text plus the canary, undecrypted, in key order."""
    out: dict[str, list[tuple[Any, ...]]] = {}
    with store._session_factory() as session:
        for column in sql_store_module.sealed_columns():
            pk = next(iter(column.table.primary_key.columns))
            rows = session.execute(select(pk, cast(column, Text)).order_by(pk)).all()
            out[f"{column.table.name}.{column.name}"] = [tuple(r) for r in rows]
        out["canary"] = [(store.read_canary(),)]
    return out


def _envelopes(raw: dict[str, list[tuple[Any, ...]]]) -> list[str]:
    found: list[str] = []
    for name, rows in raw.items():
        for row in rows:
            value = row[-1]
            if value is None:
                continue
            if name != "canary" and value.startswith('"'):
                value = json.loads(value)
            if isinstance(value, str) and crypto.is_well_formed_envelope(value):
                found.append(value)
    return found


def _opens(key: bytes, envelope: str) -> bool:
    try:
        crypto.decrypt_with_key(key, envelope)
    except crypto.DecryptError:
        return False
    return True


async def _rotate(client: httpx.AsyncClient, old: bytes, new: bytes) -> httpx.Response:
    return await client.post("/v1/rotate-key", json={"old_key": _b64(old), "new_key": _b64(new)})


async def _unlock(client: httpx.AsyncClient, key: bytes) -> httpx.Response:
    return await client.post("/v1/unlock", json={"key": _b64(key)})


def _db_file(store: SqlChatStore) -> Path:
    path = store.database_file()
    assert path is not None
    return path


def _copy_file(store: SqlChatStore) -> Path:
    return _db_file(store).with_name(_db_file(store).name + key_rotation.COPY_SUFFIX)


# --- The round trip --------------------------------------------------------------------


async def test_rotation_reseals_every_column_and_the_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    assert all(_opens(OLD, e) for e in _envelopes(before))

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert response.json() == {"status": "rotated"}
    after = _raw(sql_store)
    sealed = _envelopes(after)
    assert (
        len(sealed) == len(_envelopes(before)) == 14
    )  # twelve columns, a second message body, and the canary
    assert all(_opens(NEW, e) for e in sealed)
    assert not any(_opens(OLD, e) for e in sealed)
    assert {k: len(v) for k, v in after.items()} == {k: len(v) for k, v in before.items()}
    # The process now holds the new key and reads the data through the column types.
    assert crypto.decrypt(sql_store.read_canary() or "") == crypto.CANARY_PLAINTEXT
    assert sql_store.list_projects().items[0].instructions == "sealed instructions"
    assert probes["epoch"] == 1
    assert probes["pause"] == probes["resume"] == 1
    assert not key_rotation.in_progress()
    assert (await client.get("/v1/projects")).status_code == 200


def test_the_rewrite_covers_every_sealed_column(sql_store: SqlChatStore) -> None:
    """A new sealed column must be rotated, and its seed added here."""
    _seed_all(sql_store, OLD)

    counts = sql_store.rotate_sealed(OLD, NEW)

    named = {f"{c.table.name}.{c.name}" for c in sql_store_module.sealed_columns()}
    assert set(counts) == named
    assert all(n >= 1 for n in counts.values()), counts


async def test_legacy_plaintext_rows_are_left_alone(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    with sql_store._engine.begin() as conn:
        chat_id = conn.execute(text("SELECT id FROM chats")).scalar_one()
        conn.execute(
            text(
                "INSERT INTO messages (id, chat_id, role, content, created_at) "
                "VALUES ('legacy', :c, 'user', 'plain old text', 2.0)"
            ),
            {"c": chat_id},
        )
        conn.execute(
            text(
                "INSERT INTO messages (id, chat_id, role, content, created_at) "
                "VALUES ('lookalike', :c, 'user', 'sotto:enc:v1:not-an-envelope', 3.0)"
            ),
            {"c": chat_id},
        )

    assert (await _rotate(client, OLD, NEW)).status_code == 200

    with sql_store._engine.connect() as conn:
        rows = dict(conn.execute(text("SELECT id, content FROM messages")).all())
    assert rows["legacy"] == "plain old text"
    assert rows["lookalike"] == "sotto:enc:v1:not-an-envelope"


# --- Refusals leave everything untouched -----------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "status", "code", "param"),
    [
        (OTHER, NEW, 409, "key_mismatch", "old_key"),
        (OLD, OLD, 400, "invalid_key", "new_key"),
        (OLD, b"short", 400, "invalid_key", "new_key"),
        (b"short", NEW, 400, "invalid_key", "old_key"),
    ],
)
async def test_refusals_change_nothing(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    old: bytes,
    new: bytes,
    status: int,
    code: str,
    param: str,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)

    response = await _rotate(client, old, new)

    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert error["param"] == param
    assert error["type"] == "invalid_request_error"
    assert _b64(old) not in response.text
    assert _b64(new) not in response.text
    assert _raw(sql_store) == before
    assert probes["epoch"] == 0
    assert not _copy_file(sql_store).exists()
    assert not key_rotation.in_progress()


async def test_a_non_base64_key_is_invalid_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    response = await client.post("/v1/rotate-key", json={"old_key": _b64(OLD), "new_key": "!!!"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_key"


async def test_encryption_off_is_refused(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    crypto.reset_for_test()

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "encryption_disabled"
    assert probes["epoch"] == 0


async def test_a_locked_store_is_refused_by_the_lock_gate(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    panic.lock()
    before = _raw(sql_store)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "orchestrator_locked"
    assert _raw(sql_store) == before


async def test_rotation_is_peer_authenticated_and_not_lock_exempt(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "/v1/rotate-key" not in main._PEER_EXEMPT_PATHS
    assert "/v1/rotate-key" not in main._LOCK_EXEMPT_PATHS
    monkeypatch.setattr(main, "require_peer_header", lambda: True)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "peer_header_required"


# --- Failures roll the whole transaction back ------------------------------------------


async def _assert_old_key_still_rules(
    client: httpx.AsyncClient, store: SqlChatStore, before: dict[str, list[tuple[Any, ...]]]
) -> None:
    assert _raw(store) == before
    assert crypto.decrypt(store.read_canary() or "") == crypto.CANARY_PLAINTEXT
    assert store.list_projects().items[0].instructions == "sealed instructions"
    assert not key_rotation.in_progress()
    assert not _copy_file(store).exists()
    assert (await client.get("/v1/projects")).status_code == 200
    panic.lock()
    assert (await _unlock(client, NEW)).status_code == 409
    assert (await _unlock(client, NEW)).json()["error"]["code"] == "key_mismatch"
    assert (await _unlock(client, OLD)).status_code == 200


async def test_a_failure_mid_rewrite_rolls_back(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    real = crypto.encrypt_with_key
    calls = {"n": 0}

    def flaky(key: bytes, plaintext: str) -> str:
        if key == NEW:
            calls["n"] += 1
            if calls["n"] == 4:
                raise RuntimeError("boom with no key material")
        return real(key, plaintext)

    monkeypatch.setattr(crypto, "encrypt_with_key", flaky)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "rotation_failed"
    assert calls["n"] >= 4
    assert probes["epoch"] == 0
    monkeypatch.setattr(crypto, "encrypt_with_key", real)
    await _assert_old_key_still_rules(client, sql_store, before)


async def test_a_failure_at_verification_rolls_back(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    real = crypto.decrypt_with_key

    def refuse_new(key: bytes, token: str) -> str:
        if key == NEW:
            raise crypto.DecryptError("injected")
        return real(key, token)

    monkeypatch.setattr(crypto, "decrypt_with_key", refuse_new)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "rotation_failed"
    assert probes["epoch"] == 0
    monkeypatch.setattr(crypto, "decrypt_with_key", real)
    await _assert_old_key_still_rules(client, sql_store, before)


def test_a_row_count_drift_fails_verification(
    sql_store: SqlChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    real = SqlChatStore._count_sealed

    calls = {"n": 0}

    def drifting(self: SqlChatStore, session: Any, column: Any) -> int:
        calls["n"] += 1
        count = real(self, session, column)
        return count + 1 if calls["n"] > len(sql_store_module.sealed_columns()) else count

    monkeypatch.setattr(SqlChatStore, "_count_sealed", drifting)

    with pytest.raises(key_rotation.RotationFailedError):
        sql_store.rotate_sealed(OLD, NEW)
    assert _raw(sql_store) == before


# --- After success ----------------------------------------------------------------------


async def test_after_success_only_the_new_key_unlocks(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    panic.lock()

    refused = await _unlock(client, OLD)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "key_mismatch"
    assert (await _unlock(client, NEW)).status_code == 200
    assert crypto.decrypt(sql_store.read_canary() or "") == crypto.CANARY_PLAINTEXT


async def test_a_failing_epoch_bump_after_the_commit_still_reports_rotated(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The commit is the point of no return: the key switches first, the epoch is best effort."""
    _seed_all(sql_store, OLD)

    def broken() -> str:
        raise RuntimeError("epoch store down")

    panic._epoch_bumpers[:] = [broken]

    with caplog.at_level("ERROR"):
        response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert response.json() == {"status": "rotated"}
    assert crypto.decrypt(sql_store.read_canary() or "") == crypto.CANARY_PLAINTEXT
    assert "epoch" in caplog.text
    assert _b64(NEW) not in caplog.text


async def test_the_in_memory_store_rotates_its_canary(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, probes: dict[str, int]
) -> None:
    memory = InMemoryChatStore()
    monkeypatch.setattr(main, "store", memory)
    crypto.configure(enabled=True)
    crypto.unlock(OLD)
    memory.write_canary(crypto.encrypt_with_key(OLD, crypto.CANARY_PLAINTEXT))

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert crypto.decrypt(memory.read_canary() or "") == crypto.CANARY_PLAINTEXT
    assert probes["epoch"] == 1


async def test_a_failure_on_the_in_memory_store_leaves_its_canary(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, probes: dict[str, int]
) -> None:
    memory = InMemoryChatStore()
    monkeypatch.setattr(main, "store", memory)
    crypto.configure(enabled=True)
    crypto.unlock(OLD)
    canary = crypto.encrypt_with_key(OLD, crypto.CANARY_PLAINTEXT)
    memory.write_canary(canary)
    real = crypto.decrypt_with_key

    def refuse_new(key: bytes, token: str) -> str:
        if key == NEW:
            raise crypto.DecryptError("injected")
        return real(key, token)

    monkeypatch.setattr(crypto, "decrypt_with_key", refuse_new)

    assert (await _rotate(client, OLD, NEW)).status_code == 500
    assert memory.read_canary() == canary
    assert crypto.is_unlocked()


# --- Quiesce ----------------------------------------------------------------------------


def _blocking_rewrite(
    store: SqlChatStore, monkeypatch: pytest.MonkeyPatch
) -> tuple[threading.Event, threading.Event]:
    """Make the store's rewrite wait on an event so a test can act while it runs."""
    started, release = threading.Event(), threading.Event()
    real = store.rotate_sealed

    def blocked(*args: Any, **kwargs: Any) -> dict[str, int]:
        started.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "rotate_sealed", blocked)
    return started, release


async def test_other_routes_answer_503_while_the_rewrite_runs(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    rotation = asyncio.create_task(_rotate(client, OLD, NEW))
    assert await asyncio.to_thread(started.wait, 10)

    busy = await client.get("/v1/projects")
    second = await _rotate(client, OLD, NEW)
    health = await client.get("/health")
    release.set()
    done = await rotation

    assert busy.status_code == 503
    assert busy.json()["error"]["code"] == "rotation_in_progress"
    assert busy.json()["error"]["type"] == "service_unavailable"
    assert int(busy.headers["Retry-After"]) >= 1
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "rotation_in_progress"
    assert health.status_code == 200
    assert done.status_code == 200
    assert (await client.get("/v1/projects")).status_code == 200
    # The gate is not the panic lock: no key was dropped, nothing was flagged locked.
    assert panic._locked is False


async def test_rotation_waits_for_a_request_already_in_flight(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    entered, leave = asyncio.Event(), asyncio.Event()

    async def slow() -> dict[str, str]:
        entered.set()
        await leave.wait()
        return {"ok": "yes"}

    main.app.add_api_route("/v1/_slow_test", slow, methods=["GET"])
    try:
        started, release = _blocking_rewrite(sql_store, monkeypatch)
        release.set()
        in_flight = asyncio.create_task(client.get("/v1/_slow_test"))
        await entered.wait()
        rotation = asyncio.create_task(_rotate(client, OLD, NEW))
        for _ in range(50):
            await asyncio.sleep(0)
        assert not started.is_set()  # still draining
        assert not rotation.done()

        leave.set()
        assert (await in_flight).status_code == 200
        assert (await rotation).status_code == 200
        assert started.is_set()
    finally:
        main.app.router.routes[:] = [
            r for r in main.app.router.routes if getattr(r, "path", "") != "/v1/_slow_test"
        ]


async def test_a_request_that_never_drains_aborts_the_rotation(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    entered, leave = asyncio.Event(), asyncio.Event()

    async def slow() -> dict[str, str]:
        entered.set()
        await leave.wait()
        return {}

    monkeypatch.setattr(key_rotation, "DRAIN_TIMEOUT_S", 0.05)
    main.app.add_api_route("/v1/_slow_test", slow, methods=["GET"])
    try:
        in_flight = asyncio.create_task(client.get("/v1/_slow_test"))
        await entered.wait()

        response = await _rotate(client, OLD, NEW)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "busy_retry"
        assert response.headers["Retry-After"]
        assert _raw(sql_store) == before
        assert not key_rotation.in_progress()
        assert probes["epoch"] == 0
        assert probes["pause"] == probes["resume"] == 1
        leave.set()
        await in_flight
    finally:
        main.app.router.routes[:] = [
            r for r in main.app.router.routes if getattr(r, "path", "") != "/v1/_slow_test"
        ]


async def test_a_panic_lock_during_the_rewrite_aborts_before_the_commit(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    rotation = asyncio.create_task(_rotate(client, OLD, NEW))
    assert await asyncio.to_thread(started.wait, 10)

    assert (await client.post("/v1/lock")).status_code == 200
    release.set()
    response = await rotation

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "orchestrator_locked"
    assert _raw(sql_store) == before
    assert not crypto.is_unlocked()  # the rotation never put a key back over the panic
    assert not key_rotation.in_progress()


def test_background_work_stands_down_while_rotating() -> None:
    from orchestrator import background_work

    assert not background_work.store_locked()
    assert key_rotation.begin()
    try:
        assert background_work.store_locked()
        assert not key_rotation.begin()
    finally:
        key_rotation.end()
    assert not background_work.store_locked()


# --- The pre-rotation copy --------------------------------------------------------------


def _copy_envelopes(path: Path) -> list[str]:
    with sqlite3.connect(path) as conn:
        canary = conn.execute("SELECT envelope FROM store_canary").fetchall()
        content = conn.execute("SELECT content FROM messages").fetchall()
    return [row[0] for row in canary + content]


async def test_a_copy_sealed_under_the_old_key_is_left_beside_the_store(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)

    assert (await _rotate(client, OLD, NEW)).status_code == 200

    copy = _copy_file(sql_store)
    assert copy.name == "rot.db.pre-rotation"
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    envelopes = _copy_envelopes(copy)
    assert envelopes
    assert all(_opens(OLD, e) for e in envelopes)
    assert not any(_opens(NEW, e) for e in envelopes)
    assert not list(copy.parent.glob("*.tmp"))


async def test_the_copy_goes_after_the_first_unlock_with_the_new_key(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_all(sql_store, OLD)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    copy = _copy_file(sql_store)
    panic.lock()

    assert (await _unlock(client, OLD)).status_code == 409  # the wrong key proves nothing
    assert copy.exists()
    assert (await _unlock(client, OTHER)).status_code == 409
    assert copy.exists()
    with caplog.at_level("INFO"):
        assert (await _unlock(client, NEW)).status_code == 200

    assert not copy.exists()
    assert "pre-rotation copy" in caplog.text


async def test_the_copy_survives_a_restart_and_goes_at_the_next_unlock(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _seed_all(sql_store, OLD)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    copy = _copy_file(sql_store)
    sql_store.close()

    # A restart: new process state, a freshly opened store on the same file, no key.
    crypto.reset_for_test()
    key_rotation.reset_for_test()
    crypto.configure(enabled=True)
    reopened = build_store(f"sqlite+pysqlite:///{tmp_path / 'rot.db'}")
    assert isinstance(reopened, SqlChatStore)
    monkeypatch.setattr(main, "store", reopened)
    assert copy.exists()

    assert (await _unlock(client, OLD)).status_code == 409
    assert copy.exists()
    assert (await _unlock(client, NEW)).status_code == 200
    assert not copy.exists()
    reopened.close()


def test_a_copy_that_is_never_followed_by_an_unlock_warns_on_every_start(
    sql_store: SqlChatStore, caplog: pytest.LogCaptureFixture
) -> None:
    copy = _copy_file(sql_store)
    copy.write_bytes(b"x")

    for _ in range(2):
        caplog.clear()
        with caplog.at_level("WARNING"):
            key_rotation.warn_if_copy_pending(sql_store)
        assert str(copy) in caplog.text
        assert "pre-rotation" in caplog.text
        assert copy.exists()


def test_no_warning_without_a_pending_copy(
    sql_store: SqlChatStore, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        key_rotation.warn_if_copy_pending(sql_store)
        key_rotation.warn_if_copy_pending(InMemoryChatStore())
    assert not caplog.records


def test_a_symlink_in_the_copy_slot_is_never_followed_or_deleted(
    sql_store: SqlChatStore, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    precious = tmp_path / "precious.txt"
    precious.write_text("keep me")
    _copy_file(sql_store).symlink_to(precious)

    with caplog.at_level("WARNING"):
        key_rotation.discard_copy_after_unlock(sql_store)

    assert precious.read_text() == "keep me"
    assert _copy_file(sql_store).is_symlink()
    assert "not a regular file" in caplog.text


def test_a_failed_delete_is_loud_and_does_not_raise(
    sql_store: SqlChatStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _copy_file(sql_store).write_bytes(b"x")

    def refuse(path: str | os.PathLike[str]) -> None:
        raise PermissionError("nope")

    monkeypatch.setattr(os, "unlink", refuse)
    with caplog.at_level("ERROR"):
        key_rotation.discard_copy_after_unlock(sql_store)

    assert "could not delete" in caplog.text
    assert str(_copy_file(sql_store)) in caplog.text


async def test_an_older_pending_copy_is_replaced_by_the_new_one(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    """Two rotations with no unlock between: only the newest copy remains, sealed under K1."""
    _seed_all(sql_store, OLD)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    assert (await _rotate(client, NEW, OTHER)).status_code == 200

    envelopes = _copy_envelopes(_copy_file(sql_store))
    assert all(_opens(NEW, e) for e in envelopes)
    assert not any(_opens(OLD, e) for e in envelopes)


async def test_the_copy_is_made_before_the_transaction_starts(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    seen: list[bool] = []
    real = sql_store.rotate_sealed

    def spy(*args: Any, **kwargs: Any) -> dict[str, int]:
        seen.append(_copy_file(sql_store).exists())
        return real(*args, **kwargs)

    monkeypatch.setattr(sql_store, "rotate_sealed", spy)

    assert (await _rotate(client, OLD, NEW)).status_code == 200
    assert seen == [True]


def test_rotation_hands_the_copy_a_path_beside_the_store(sql_store: SqlChatStore) -> None:
    assert key_rotation.copy_path(sql_store) == _copy_file(sql_store)
    assert key_rotation.copy_path(InMemoryChatStore()) is None


def test_the_unlock_hook_is_a_noop_without_a_copy(sql_store: SqlChatStore) -> None:
    key_rotation.discard_copy_after_unlock(sql_store)
    key_rotation.discard_copy_after_unlock(InMemoryChatStore())


# --- Fix round 1: stragglers, unlock, panic, confirm -------------------------------------


def _chat_id(store: SqlChatStore) -> str:
    with store._session_factory() as session:
        found = session.execute(select(ChatRow.id)).scalars().first()
    assert found is not None
    return str(found)


def _is_paused_refusal(exc: BaseException | None) -> bool:
    """Whether ``exc`` or anything it wraps is the sealing-paused refusal."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if type(exc).__name__ == "SealingPausedError":
            return True
        exc = getattr(exc, "orig", None) or exc.__cause__
    return False


def _straggler(store: SqlChatStore, chat_id: str) -> list[BaseException]:
    """Run one ``append_message`` on a second thread and return what it raised."""
    errors: list[BaseException] = []

    def go() -> None:
        try:
            store.append_message(chat_id, Message(role="user", content="straggler"))
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=go)
    worker.start()
    worker.join(20)
    assert not worker.is_alive()
    return errors


def _message_count(store: SqlChatStore) -> int:
    with store._session_factory() as session:
        return len(session.execute(text("SELECT id FROM messages")).all())


@pytest.mark.parametrize("phase", ["before_the_transaction", "inside_the_transaction"])
async def test_a_writer_that_binds_during_the_rewrite_is_refused(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    _seed_all(sql_store, OLD)
    chat_id = _chat_id(sql_store)
    messages_before = _message_count(sql_store)
    errors: list[BaseException] = []
    real = sql_store.rotate_sealed

    def wrapped(old: bytes, new: bytes, *, before_commit: Any = None) -> dict[str, int]:
        if phase == "before_the_transaction":
            errors.extend(_straggler(sql_store, chat_id))
            return real(old, new, before_commit=before_commit)

        def hook() -> None:
            errors.extend(_straggler(sql_store, chat_id))
            if before_commit is not None:
                before_commit()

        return real(old, new, before_commit=hook)

    monkeypatch.setattr(sql_store, "rotate_sealed", wrapped)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert len(errors) == 1 and _is_paused_refusal(errors[0]), errors
    assert _message_count(sql_store) == messages_before
    assert all(_opens(NEW, e) and not _opens(OLD, e) for e in _envelopes(_raw(sql_store)))
    assert not crypto.sealing_paused()
    # Sealing works again, under the new key.
    sql_store.append_message(chat_id, Message(role="user", content="after"))
    assert crypto.key_matches(NEW)


async def test_sealing_resumes_after_a_failed_rotation(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    seen: list[bool] = []

    def failing(*args: Any, **kwargs: Any) -> dict[str, int]:
        seen.append(crypto.sealing_paused())
        raise RuntimeError("boom")

    monkeypatch.setattr(sql_store, "rotate_sealed", failing)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 500
    assert seen == [True]
    assert not crypto.sealing_paused()
    sql_store.append_message(_chat_id(sql_store), Message(role="user", content="still old"))


async def test_the_encrypt_refusal_is_mapped_to_a_retryable_envelope(
    client: httpx.AsyncClient, sql_store: SqlChatStore
) -> None:
    _seed_all(sql_store, OLD)
    crypto.pause_sealing()
    try:
        response = await client.post(
            "/v1/projects",
            json={"name": "late", "instructions": "sealed"},
            headers={"X-Sotto-Peer": "p"},
        )
    finally:
        crypto.resume_sealing()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rotation_in_progress"
    assert int(response.headers["Retry-After"]) >= 1


async def test_rotation_waits_for_a_detached_sync_write(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    release.set()
    gate = asyncio.Event()

    async def detached() -> None:
        await gate.wait()

    write = asyncio.ensure_future(detached())
    main.sync_hub.track(write)
    rotation = asyncio.create_task(_rotate(client, OLD, NEW))
    await asyncio.sleep(0.3)
    assert not started.is_set()
    assert not rotation.done()

    gate.set()
    assert (await rotation).status_code == 200
    assert started.is_set()


async def test_rotation_waits_for_a_background_store_thread(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator import background_work

    _seed_all(sql_store, OLD)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    release.set()
    gate = asyncio.Event()
    thread = asyncio.ensure_future(gate.wait())
    background_work._store_threads.add(thread)
    try:
        rotation = asyncio.create_task(_rotate(client, OLD, NEW))
        await asyncio.sleep(0.3)
        assert not started.is_set()
        gate.set()
        assert (await rotation).status_code == 200
        assert started.is_set()
    finally:
        gate.set()
        await thread
        background_work._store_threads.discard(thread)


async def test_a_detached_sync_write_that_never_ends_aborts_the_rotation(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    monkeypatch.setattr(key_rotation, "IDLE_TIMEOUT_S", 0.05)
    gate = asyncio.Event()

    async def detached() -> None:
        await gate.wait()

    write = asyncio.ensure_future(detached())
    main.sync_hub.track(write)
    try:
        response = await _rotate(client, OLD, NEW)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "busy_retry"
        assert response.headers["Retry-After"]
        assert _raw(sql_store) == before
        assert not key_rotation.in_progress()
        assert not crypto.sealing_paused()
        assert probes["epoch"] == 0
    finally:
        gate.set()
        await write


async def test_a_background_store_thread_that_never_ends_aborts_the_rotation(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator import background_work

    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    monkeypatch.setattr(key_rotation, "IDLE_TIMEOUT_S", 0.05)
    gate = asyncio.Event()
    thread = asyncio.ensure_future(gate.wait())
    background_work._store_threads.add(thread)
    try:
        response = await _rotate(client, OLD, NEW)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "busy_retry"
        assert _raw(sql_store) == before
        assert not crypto.sealing_paused()
    finally:
        gate.set()
        await thread
        background_work._store_threads.discard(thread)


# --- Unlock during a rotation (I2) -----------------------------------------------------


async def test_unlock_is_refused_while_a_rotation_runs(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    from orchestrator import unlock_check

    proofs: list[bytes] = []
    monkeypatch.setattr(unlock_check, "prove_offered_key", lambda _s, key: proofs.append(key))
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    rotation = asyncio.create_task(_rotate(client, OLD, NEW))
    assert await asyncio.to_thread(started.wait, 10)
    resumed = probes["resume"]

    refused = await _unlock(client, OLD)
    keyless = await client.post("/v1/unlock", json={"key": None})
    lock = await client.post("/v1/lock")
    release.set()
    done = await rotation

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "rotation_in_progress"
    assert refused.headers["Retry-After"] == "2"
    assert keyless.status_code == 409
    assert lock.status_code == 200  # a panic still wins
    assert probes["resume"] == resumed  # nothing resumed the acceptor mid-rotation
    assert proofs == []  # the refusal came before any key was proved
    assert done.status_code == 503  # the lock landed mid-rewrite, so it rolled back


async def test_an_unlock_proven_before_the_commit_cannot_put_the_old_key_back(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator import unlock_check

    _seed_all(sql_store, OLD)
    proven, go = threading.Event(), threading.Event()
    real_prove = unlock_check.prove_offered_key

    def slow_prove(store: Any, key: bytes) -> None:
        real_prove(store, key)
        proven.set()
        assert go.wait(10)

    monkeypatch.setattr(unlock_check, "prove_offered_key", slow_prove)
    unlock = asyncio.create_task(_unlock(client, OLD))
    assert await asyncio.to_thread(proven.wait, 10)

    assert (await _rotate(client, OLD, NEW)).status_code == 200
    go.set()
    late = await unlock

    assert late.status_code == 409
    assert late.json()["error"]["code"] == "rotation_in_progress"
    assert crypto.key_matches(NEW)
    assert not crypto.key_matches(OLD)


async def test_an_unlock_never_resumes_the_acceptor_for_a_rotation_that_just_began(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    real = main._hold_key_unless_rotated

    def hold_then_a_rotation_begins(raw_key: bytes | None, switches: int) -> None:
        real(raw_key, switches)
        assert key_rotation.begin()

    monkeypatch.setattr(main, "_hold_key_unless_rotated", hold_then_a_rotation_begins)
    try:
        response = await _unlock(client, OLD)
        assert response.status_code == 200
        assert probes["resume"] == 0
    finally:
        key_rotation.end()


async def test_a_failed_key_switch_refuses_an_unlock_that_began_before_the_commit(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unlock that proved OLD before the commit must not hold OLD after a failed switch."""
    _seed_all(sql_store, OLD)
    switches = key_rotation.generation()  # the unlock read this, then proved OLD

    def failing_unlock(_raw: bytes) -> None:
        raise RuntimeError("could not hold the new key")

    monkeypatch.setattr(crypto, "unlock", failing_unlock)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    monkeypatch.undo()

    assert not crypto.is_unlocked()
    with pytest.raises(key_rotation.RotationInProgressError):
        main._hold_key_unless_rotated(OLD, switches)
    assert not crypto.key_matches(OLD)


async def test_a_keyless_unlock_keeps_the_lock_while_the_held_key_is_stale(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a double failure OLD is still held; an empty-field unlock must not lift the lock."""
    _seed_all(sql_store, OLD)
    monkeypatch.setattr(main, "_switch_key_after_commit", _boom)
    real_lock = crypto.lock
    monkeypatch.setattr(crypto, "lock", _boom)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    assert panic.is_locked()
    assert crypto.key_matches(OLD)
    monkeypatch.setattr(crypto, "lock", real_lock)
    resumes = probes["resume"]

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "key_required"
    assert panic.is_locked()
    assert not crypto.is_unlocked()  # the stale key is dropped
    assert probes["resume"] == resumes
    assert (await client.get("/v1/projects")).status_code == 503
    monkeypatch.undo()
    assert (await _unlock(client, NEW)).status_code == 200


async def test_a_keyless_unlock_with_a_good_held_key_still_lifts_the_lock(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    panic._locked = True  # a panic flag alone: the held key still opens the canary

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 200
    assert not panic.is_locked()
    assert crypto.key_matches(OLD)


def test_startup_does_not_hold_an_env_key_that_fails_the_canary(
    sql_store: SqlChatStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A SOTTO_STORE_KEY left over from before a rotation stays out; the phone delivers."""
    _seed_all(sql_store, NEW)  # the store and its canary are sealed under NEW
    crypto.unlock(OLD)  # configure_from_env held the stale env key

    with caplog.at_level("WARNING"):
        main._open_stores()

    assert not crypto.is_unlocked()
    assert main._store_locked()
    assert _b64(OLD) not in caplog.text
    assert "SOTTO_STORE_KEY" in caplog.text


def test_startup_keeps_an_env_key_that_opens_the_canary(sql_store: SqlChatStore) -> None:
    _seed_all(sql_store, OLD)

    main._open_stores()

    assert crypto.key_matches(OLD)


def test_startup_keeps_an_env_key_when_the_store_has_no_canary(sql_store: SqlChatStore) -> None:
    crypto.configure(enabled=True)
    crypto.unlock(OLD)

    main._open_stores()

    assert crypto.key_matches(OLD)


def _flip_a_body_byte(envelope: str) -> str:
    """Return ``envelope`` with one ciphertext byte flipped: still well formed, no longer opens."""
    prefix = crypto.ENVELOPE_PREFIX
    blob = bytearray(base64.b64decode(envelope[len(prefix) :]))
    blob[-1] ^= 0x01
    damaged = prefix + base64.b64encode(bytes(blob)).decode("ascii")
    assert crypto.is_well_formed_envelope(damaged)
    return damaged


def test_startup_drops_a_stale_env_key_when_the_canary_is_damaged(sql_store: SqlChatStore) -> None:
    """A canary that is no envelope proves nothing, so the sealed rows decide.

    The rows are under NEW and the held key is OLD, so no sealed row opens under it: it is
    stale and stays out, as it would past a well-formed canary.
    """
    _seed_all(sql_store, NEW)
    sql_store.replace_canary("not an envelope")
    crypto.unlock(OLD)

    main._open_stores()

    assert not crypto.is_unlocked()


def test_startup_drops_a_stale_env_key_when_the_canary_is_missing(sql_store: SqlChatStore) -> None:
    _seed_all(sql_store, NEW)
    with sql_store._session_factory() as session, session.begin():
        session.execute(text("DELETE FROM store_canary"))
    assert sql_store.read_canary() is None
    crypto.unlock(OLD)

    main._open_stores()

    assert not crypto.is_unlocked()


def test_startup_keeps_an_env_key_when_the_damaged_canary_has_no_samples(
    sql_store: SqlChatStore,
) -> None:
    """With no sealed row there is nothing to prove against, so the key stays held."""
    sql_store.write_canary("not an envelope")
    crypto.configure(enabled=True)
    crypto.unlock(OLD)

    main._open_stores()

    assert crypto.key_matches(OLD)


def test_startup_keeps_the_right_env_key_when_the_canary_is_damaged(
    sql_store: SqlChatStore,
) -> None:
    _seed_all(sql_store, OLD)
    sql_store.replace_canary("not an envelope")

    main._open_stores()

    assert crypto.key_matches(OLD)


async def test_a_keyless_unlock_drops_a_stale_key_when_the_canary_is_damaged(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, NEW)
    sql_store.replace_canary("not an envelope")
    crypto.unlock(OLD)
    panic._locked = True

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "key_required"
    assert not crypto.is_unlocked()


def test_startup_keeps_an_env_key_that_opens_the_store_past_a_corrupted_canary(
    sql_store: SqlChatStore,
) -> None:
    _seed_all(sql_store, OLD)
    sql_store.replace_canary(_flip_a_body_byte(sql_store.read_canary() or ""))

    main._open_stores()

    assert crypto.key_matches(OLD)


def test_startup_drops_a_wrong_env_key_past_a_corrupted_canary(sql_store: SqlChatStore) -> None:
    _seed_all(sql_store, NEW)
    sql_store.replace_canary(_flip_a_body_byte(sql_store.read_canary() or ""))
    crypto.unlock(OLD)

    main._open_stores()

    assert not crypto.is_unlocked()


async def test_a_keyless_unlock_keeps_a_key_that_opens_the_store_past_a_corrupted_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    sql_store.replace_canary(_flip_a_body_byte(sql_store.read_canary() or ""))
    panic._locked = True

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 200
    assert crypto.key_matches(OLD)


async def test_a_corrupted_canary_does_not_refuse_the_right_key_and_is_repaired(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    sql_store.replace_canary(_flip_a_body_byte(sql_store.read_canary() or ""))
    crypto.lock()
    panic._locked = True

    response = await _unlock(client, OLD)

    assert response.status_code == 200
    assert key_rotation.canary_opens(sql_store, OLD)


async def test_a_corrupted_canary_still_refuses_a_wrong_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    damaged = _flip_a_body_byte(sql_store.read_canary() or "")
    sql_store.replace_canary(damaged)
    crypto.lock()
    panic._locked = True

    response = await _unlock(client, OTHER)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert sql_store.read_canary() == damaged


async def test_the_old_key_after_a_rotation_is_still_a_mismatch(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    """Every envelope is under the new key after a commit, so no sample opens for the old one."""
    _seed_all(sql_store, OLD)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    crypto.lock()
    panic._locked = True

    response = await _unlock(client, OLD)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"


async def test_an_anchor_parked_during_a_rotation_runs_after_it(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    scheduled: list[str] = []
    monkeypatch.setattr(main, "_anchor_after_unlock", (object(), "m1"))
    monkeypatch.setattr(main, "selected_model", lambda: "m1")
    monkeypatch.setattr(
        main.models_rest, "schedule_anchor", lambda tag, *_a, **_k: scheduled.append(tag)
    )

    assert (await _rotate(client, OLD, NEW)).status_code == 200

    assert scheduled == ["m1"]


async def test_an_anchor_stays_parked_when_the_rotation_ends_locked(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    scheduled: list[str] = []
    monkeypatch.setattr(main, "_anchor_after_unlock", (object(), "m1"))
    monkeypatch.setattr(main, "selected_model", lambda: "m1")
    monkeypatch.setattr(
        main.models_rest, "schedule_anchor", lambda tag, *_a, **_k: scheduled.append(tag)
    )
    monkeypatch.setattr(main, "_switch_key_after_commit", _boom)

    assert (await _rotate(client, OLD, NEW)).status_code == 200

    assert scheduled == []


# --- A panic during the quiesce or drain (I3) -------------------------------------------


async def test_a_panic_lock_during_the_drain_stops_the_rotation_before_the_copy(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    entered, leave = asyncio.Event(), asyncio.Event()

    async def slow() -> dict[str, str]:
        entered.set()
        await leave.wait()
        return {}

    touched: list[str] = []
    waited: list[str] = []

    async def spy_wait(*_waiters: Any) -> bool:
        waited.append("idle")
        return True

    monkeypatch.setattr(key_rotation, "wait_idle", spy_wait)
    monkeypatch.setattr(sql_store, "snapshot_to", lambda dest: touched.append("copy"))
    monkeypatch.setattr(sql_store, "rotate_sealed", lambda *a, **k: touched.append("rewrite") or {})
    main.app.add_api_route("/v1/_slow_test", slow, methods=["GET"])
    try:
        in_flight = asyncio.create_task(client.get("/v1/_slow_test"))
        await entered.wait()
        rotation = asyncio.create_task(_rotate(client, OLD, NEW))
        for _ in range(20):
            await asyncio.sleep(0)
        assert (await client.post("/v1/lock")).status_code == 200
        leave.set()
        await in_flight
        response = await rotation
    finally:
        main.app.router.routes[:] = [
            r for r in main.app.router.routes if getattr(r, "path", "") != "/v1/_slow_test"
        ]

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "orchestrator_locked"
    assert touched == []
    assert waited == []  # it stopped before it waited for anything else
    assert not _copy_file(sql_store).exists()
    assert not key_rotation.in_progress()
    assert not crypto.sealing_paused()
    assert _raw(sql_store) == before


async def test_a_panic_lock_while_waiting_for_detached_writes_stops_before_the_copy(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    touched: list[str] = []

    async def lock_while_waiting(*_waiters: Any) -> bool:
        await asyncio.to_thread(panic.lock)
        return True

    monkeypatch.setattr(key_rotation, "wait_idle", lock_while_waiting)
    monkeypatch.setattr(sql_store, "snapshot_to", lambda dest: touched.append("copy"))

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "orchestrator_locked"
    assert touched == []
    assert not crypto.sealing_paused()
    assert _raw(sql_store) == before


def test_rotate_store_checks_the_lock_before_it_copies_anything(
    sql_store: SqlChatStore,
) -> None:
    _seed_all(sql_store, OLD)

    def refuse() -> None:
        raise key_rotation.RotationAbortedError("locked")

    with pytest.raises(key_rotation.RotationAbortedError):
        key_rotation.rotate_store(sql_store, OLD, NEW, before_copy=refuse)

    assert not _copy_file(sql_store).exists()


async def test_a_panic_racing_the_key_switch_leaves_no_key_resident(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    real = panic.is_locked
    calls = {"after_commit": False}
    real_switch = key_rotation.switch_key

    def switching(new_key: bytes) -> None:
        calls["after_commit"] = True
        real_switch(new_key)

    monkeypatch.setattr(key_rotation, "switch_key", switching)

    def racing() -> bool:
        # The first look after the commit sees no panic; a panic lands right after it.
        if calls["after_commit"]:
            return True
        return real()

    monkeypatch.setattr(panic, "is_locked", racing)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert not crypto.is_unlocked()
    assert not crypto.sealing_paused()


# --- The gate answers after the peer check (N5) ------------------------------------------


async def test_an_unauthenticated_caller_cannot_see_that_a_rotation_runs(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_all(sql_store, OLD)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    rotation = asyncio.create_task(_rotate(client, OLD, NEW))
    assert await asyncio.to_thread(started.wait, 10)
    monkeypatch.setattr(main, "require_peer_header", lambda: True)

    anonymous = await client.get("/v1/projects")
    peer = await client.get("/v1/projects", headers={"X-Sotto-Peer": "p"})
    release.set()
    await rotation

    assert anonymous.status_code == 403
    assert anonymous.json()["error"]["code"] == "peer_header_required"
    assert peer.status_code == 503
    assert peer.json()["error"]["code"] == "rotation_in_progress"


# --- Verification (N2) -------------------------------------------------------------------


def test_a_value_that_opens_only_under_the_old_key_fails_verification(
    sql_store: SqlChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    real = SqlChatStore._rewrite_column

    def plant(self: SqlChatStore, session: Any, column: Any, old: bytes, new: bytes) -> Any:
        result = real(self, session, column, old, new)
        if column.table.name == "memory" and column.name == "content":
            session.execute(
                text("UPDATE memory SET content = :v"),
                {"v": crypto.encrypt_with_key(OLD, "sealed memory")},
            )
        return result

    monkeypatch.setattr(SqlChatStore, "_rewrite_column", plant)

    with pytest.raises(key_rotation.RotationFailedError, match="does not open under the new key"):
        sql_store.rotate_sealed(OLD, NEW)
    assert _raw(sql_store) == before


def test_rows_that_swap_plaintexts_fail_the_digest_comparison(
    sql_store: SqlChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_all(sql_store, OLD)
    sql_store.append_message(_chat_id(sql_store), Message(role="user", content="second body"))
    before = _raw(sql_store)
    real = SqlChatStore._rewrite_column

    def swap(self: SqlChatStore, session: Any, column: Any, old: bytes, new: bytes) -> Any:
        result = real(self, session, column, old, new)
        if column.table.name == "messages" and column.name == "content":
            rows = session.execute(text("SELECT id, content FROM messages ORDER BY id")).all()
            assert len(rows) >= 2
            (id_a, a), (id_b, b) = rows[0], rows[1]
            session.execute(
                text("UPDATE messages SET content = :v WHERE id = :i"), {"v": b, "i": id_a}
            )
            session.execute(
                text("UPDATE messages SET content = :v WHERE id = :i"), {"v": a, "i": id_b}
            )
        return result

    monkeypatch.setattr(SqlChatStore, "_rewrite_column", swap)

    with pytest.raises(key_rotation.RotationFailedError, match=r"messages\.content"):
        sql_store.rotate_sealed(OLD, NEW)
    assert _raw(sql_store) == before


# --- Logs and messages (N4, N6) ----------------------------------------------------------


async def test_a_failed_rewrite_logs_no_ciphertext(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_all(sql_store, OLD)
    with sql_store._session_factory() as session:
        session.execute(
            text(
                "CREATE TRIGGER refuse_update BEFORE UPDATE OF content ON messages "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )
        session.commit()

    with caplog.at_level("DEBUG"):
        response = await _rotate(client, OLD, NEW)

    assert response.status_code == 500
    assert "refused" in caplog.text  # the failure itself is logged
    assert "sotto:enc:v1:" not in caplog.text
    assert "sotto:enc:v1:" not in response.text


async def test_a_third_key_row_names_its_column_in_the_error(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    with sql_store._session_factory() as session:
        session.execute(
            text("UPDATE memory SET content = :v"),
            {"v": crypto.encrypt_with_key(OTHER, "third key")},
        )
        session.commit()
    before = _raw(sql_store)

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "rotation_failed"
    assert "memory.content" in error["message"]
    assert "sotto:enc:v1:" not in response.text
    assert _raw(sql_store) == before


# --- Copy and sweeper guards (N3) --------------------------------------------------------


async def _rotated_with_copy(client: httpx.AsyncClient, store: SqlChatStore) -> Path:
    _seed_all(store, OLD)
    assert (await _rotate(client, OLD, NEW)).status_code == 200
    copy = _copy_file(store)
    assert copy.exists()
    return copy


async def test_the_copy_is_kept_while_another_rotation_runs(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    assert key_rotation.begin()
    try:
        key_rotation.discard_copy_after_unlock(sql_store, NEW)
        assert copy.exists()
    finally:
        key_rotation.end()
    key_rotation.discard_copy_after_unlock(sql_store, NEW)
    assert not copy.exists()


async def test_the_copy_is_kept_when_the_key_does_not_open_the_live_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)

    key_rotation.discard_copy_after_unlock(sql_store, OLD)  # the canary is under NEW now
    key_rotation.discard_copy_after_unlock(sql_store, OTHER)
    assert copy.exists()

    key_rotation.discard_copy_after_unlock(sql_store, NEW)
    assert not copy.exists()


async def test_the_retention_sweepers_stand_down_while_a_rotation_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class FakeMemory:
        def sweep_retention(self, *args: Any) -> Any:
            calls.append("memory")
            raise RuntimeError("stop")

    class FakeAudit:
        def prune(self, *args: Any) -> None:
            calls.append("audit")

    monkeypatch.setattr(main, "memory_store", FakeMemory())
    monkeypatch.setattr(main, "_audit_log", FakeAudit())
    assert key_rotation.begin()
    try:
        tasks = [
            asyncio.create_task(main._retention_sweep_loop(0.0)),
            asyncio.create_task(main._audit_sweep_loop(0.0, window_seconds=1.0)),
        ]
        for _ in range(30):
            await asyncio.sleep(0)
        assert calls == []
    finally:
        key_rotation.end()
    for _ in range(30):
        await asyncio.sleep(0.001)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert {"memory", "audit"} <= set(calls)


# --- The confirm route -------------------------------------------------------------------


async def _confirm(
    client: httpx.AsyncClient, key: bytes | str, *, probe: bool | None = None
) -> httpx.Response:
    value = key if isinstance(key, str) else _b64(key)
    body: dict[str, object] = {"key": value}
    if probe is not None:
        body["probe"] = probe
    return await client.post("/v1/rotate-key/confirm", json=body)


async def test_confirm_deletes_the_copy_without_touching_the_session(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    epochs, resumes = probes["epoch"], probes["resume"]

    response = await _confirm(client, NEW)

    assert response.status_code == 200
    assert response.json() == {"status": "confirmed"}
    assert not copy.exists()
    assert probes["epoch"] == epochs  # no second epoch bump
    assert probes["resume"] == resumes  # no acceptor resume
    assert crypto.key_matches(NEW)  # the Mac stayed unlocked
    assert (await client.get("/v1/projects")).status_code == 200


async def test_confirm_with_the_wrong_key_leaves_the_copy(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)

    for wrong in (OLD, OTHER):
        response = await _confirm(client, wrong)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "key_mismatch"
        assert copy.exists()


async def test_confirm_needs_the_key_to_be_the_held_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    crypto.unlock(OTHER)  # the canary opens under NEW, but this process holds another key

    response = await _confirm(client, NEW)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert copy.exists()


async def test_confirm_needs_the_key_to_open_the_live_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    sql_store.replace_canary(crypto.encrypt_with_key(OTHER, crypto.CANARY_PLAINTEXT))

    response = await _confirm(client, NEW)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert copy.exists()


async def test_confirm_without_a_copy_is_still_confirmed(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    assert (await _confirm(client, NEW)).status_code == 200
    assert not copy.exists()

    again = await _confirm(client, NEW)

    assert again.status_code == 200
    assert again.json() == {"status": "confirmed"}


async def test_confirm_with_a_malformed_key_is_invalid_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)

    response = await _confirm(client, "not base64!!")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_key"


async def test_confirm_during_a_rotation_is_refused_and_the_copy_stays(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    rotation = asyncio.create_task(_rotate(client, NEW, OTHER))
    assert await asyncio.to_thread(started.wait, 10)

    probed: list[bytes] = []
    monkeypatch.setattr(key_rotation, "canary_opens", lambda _s, key: probed.append(key) or True)
    response = await _confirm(client, NEW)
    release.set()
    await rotation

    assert probed == []  # refused before it read anything
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rotation_in_progress"
    assert response.headers["Retry-After"] == "2"
    assert copy.exists()  # the second rotation replaced it, never the confirm deleting it


async def test_confirm_is_peer_authenticated_and_not_lock_exempt(
    client: httpx.AsyncClient, sql_store: SqlChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "/v1/rotate-key/confirm" not in main._PEER_EXEMPT_PATHS
    assert "/v1/rotate-key/confirm" not in main._LOCK_EXEMPT_PATHS
    _seed_all(sql_store, OLD)
    monkeypatch.setattr(main, "require_peer_header", lambda: True)
    anonymous = await _confirm(client, OLD)
    assert anonymous.status_code == 403
    assert anonymous.json()["error"]["code"] == "peer_header_required"
    monkeypatch.undo()

    panic.lock()
    locked = await _confirm(client, OLD)
    assert locked.status_code == 503
    assert locked.json()["error"]["code"] == "orchestrator_locked"


async def test_confirm_works_after_a_restart_with_the_copy_still_on_disk(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    database = _db_file(sql_store)
    sql_store.close()
    reopened = build_store(f"sqlite+pysqlite:///{database}")
    assert isinstance(reopened, SqlChatStore)
    monkeypatch.setattr(main, "store", reopened)
    try:
        assert copy.exists()
        assert (await _confirm(client, NEW)).status_code == 200
        assert not copy.exists()
    finally:
        reopened.close()


# --- Fix round 2: the epoch bump under a panic, every store thread tracked --------------


async def test_a_panic_after_the_commit_leaves_the_engines_untouched(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A panic between the commit and the bump must not reconnect the disposed engines."""
    _seed_all(sql_store, OLD)
    real = panic.is_locked
    after_commit = {"yes": False}
    real_switch = key_rotation.switch_key

    def switching(new_key: bytes) -> None:
        real_switch(new_key)
        after_commit["yes"] = True

    monkeypatch.setattr(key_rotation, "switch_key", switching)
    monkeypatch.setattr(panic, "is_locked", lambda: after_commit["yes"] or real())

    response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert response.json() == {"status": "rotated"}
    assert probes["epoch"] == 0


async def test_an_unlocked_rotation_bumps_the_epoch_exactly_once(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
) -> None:
    _seed_all(sql_store, OLD)

    assert (await _rotate(client, OLD, NEW)).status_code == 200
    assert probes["epoch"] == 1


def _blocked_store_thread(release: threading.Event, landed: list[str]) -> Any:
    def work() -> None:
        assert release.wait(10)
        landed.append("done")

    return work


async def test_a_store_thread_whose_awaiter_was_cancelled_is_waited_for(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator import background_work

    _seed_all(sql_store, OLD)
    chat_id = _chat_id(sql_store)
    release = threading.Event()
    started = threading.Event()

    def write_then_wait() -> None:
        started.set()
        assert release.wait(10)
        sql_store.append_message(chat_id, Message(role="user", content="late"))

    awaiter = asyncio.create_task(background_work.store_call(write_then_wait))
    while not started.is_set():
        await asyncio.sleep(0.01)
    awaiter.cancel()
    await asyncio.gather(awaiter, return_exceptions=True)

    rotation = asyncio.create_task(_rotate(client, OLD, NEW))
    await asyncio.sleep(0.3)
    assert not rotation.done()
    release.set()
    assert (await rotation).status_code == 200

    assert all(_opens(NEW, e) and not _opens(OLD, e) for e in _envelopes(_raw(sql_store)))
    assert not background_work._store_threads


async def test_a_store_thread_that_outlives_the_wait_answers_busy_retry(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator import background_work

    _seed_all(sql_store, OLD)
    before = _raw(sql_store)
    monkeypatch.setattr(key_rotation, "IDLE_TIMEOUT_S", 0.05)
    release = threading.Event()
    started = threading.Event()

    def blocked() -> None:
        started.set()
        assert release.wait(10)

    awaiter = asyncio.create_task(background_work.store_call(blocked))
    while not started.is_set():
        await asyncio.sleep(0.01)
    awaiter.cancel()
    await asyncio.gather(awaiter, return_exceptions=True)
    try:
        response = await _rotate(client, OLD, NEW)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "busy_retry"
        assert _raw(sql_store) == before
        # The registration lives until the thread ends, not until the awaiter is cancelled.
        assert len(background_work._store_threads) == 1
    finally:
        release.set()
        await background_work.wait_store_calls()
    assert not background_work._store_threads


async def test_a_retention_sweep_cancelled_in_its_thread_is_still_waited_for(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator import background_work

    _seed_all(sql_store, OLD)
    release = threading.Event()
    started = threading.Event()

    class SlowMemory:
        def sweep_retention(self, *args: Any) -> Any:
            started.set()
            assert release.wait(10)
            raise RuntimeError("stop")

    monkeypatch.setattr(main, "memory_store", SlowMemory())
    sweeper = asyncio.create_task(main._retention_sweep_loop(0.0))
    while not started.is_set():
        await asyncio.sleep(0.01)
    sweeper.cancel()
    await asyncio.gather(sweeper, return_exceptions=True)
    monkeypatch.setattr(key_rotation, "IDLE_TIMEOUT_S", 0.05)
    try:
        response = await _rotate(client, OLD, NEW)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "busy_retry"
    finally:
        release.set()
        await background_work.wait_store_calls()


# Callees that a bare thread hop may name in main.py and rest.py: none of them is a
# store call that can seal a value (lock and unlock machinery, the rotation's own
# steps, building the stores, and a report file). Everything else goes through
# ``background_work.store_call`` so a rotation waits for it.
_BARE_THREAD_ALLOWED = {
    "_open_stores",
    "_quiesce_for_rotation",
    "_switch_key_after_commit",
    "panic.lock",
    "panic.bump_epoch",
    "unlock_check.prove_offered_key",
    "key_rotation.canary_opens",
    "key_rotation.discard_copy_after_unlock",
    "functools.partial(_hold_key_unless_rotated, raw_key, switches)",
    "functools.partial(key_rotation.rotate_store, store, old_key, new_key, "
    "before_copy=_refuse_if_locked, before_commit=_refuse_if_locked)",
}


# Modules whose thread hops are covered another way: the sync hub waits for its own detached
# writes (``wait_idle``), the acceptor's pause waits for a running tool-policy pass, and the
# model and eval routes touch no store. ``background_work.py`` holds the tracked helper itself.
_HOP_MODULES_COVERED_ELSEWHERE = {
    "background_work.py",
    "sync_engine.py",
    "tool_projection.py",
    "sync_acceptor.py",
    "models_rest.py",
    "eval_rest.py",
}

# Every spelling of a thread hop the guard looks for.
_HOP_CALLEES = {
    "asyncio.to_thread",
    "to_thread",
    "run_in_threadpool",
    "anyio.to_thread.run_sync",
    "to_thread.run_sync",
    "loop.run_in_executor",
    "asyncio.get_running_loop().run_in_executor",
}


def test_no_bare_thread_hop_touches_a_store_outside_the_tracked_helper() -> None:
    import ast

    root = Path(main.__file__).parent
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[0] == "eval" or path.name in _HOP_MODULES_COVERED_ELSEWHERE:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            callee = ast.unparse(node.func)
            if callee not in _HOP_CALLEES:
                continue
            target = ast.unparse(node.args[0])
            if path.name in ("main.py", "rest.py") and target in _BARE_THREAD_ALLOWED:
                continue
            offenders.append(f"{rel}:{node.lineno} {callee}({target})")
    assert not offenders, offenders


# --- Fix round 3: nothing after the commit may turn the answer into a 500 ---------------


def _boom(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("step failed after the commit")


@pytest.mark.parametrize(
    ("target", "attribute"),
    [
        (main, "_switch_key_after_commit"),
        (main, "_resume_sync_acceptor"),
        (crypto, "resume_sealing"),
        (key_rotation, "end"),
    ],
)
async def test_a_step_failing_after_the_commit_still_reports_rotated(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    target: Any,
    attribute: str,
) -> None:
    """The store is sealed under NEW at the commit, so the phone must hear 200 whatever follows."""
    _seed_all(sql_store, OLD)
    if attribute == "end":
        real_end = key_rotation.end
        calls: list[int] = []

        def end_once_broken() -> None:
            calls.append(1)
            real_end()
            raise RuntimeError("step failed after the commit")

        monkeypatch.setattr(target, attribute, end_once_broken)
    else:
        monkeypatch.setattr(target, attribute, _boom)

    with caplog.at_level("ERROR"):
        response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert response.json() == {"status": "rotated"}
    assert _b64(NEW) not in caplog.text
    assert "sotto:enc:v1:" not in caplog.text
    assert "after the commit" in caplog.text or attribute in caplog.text
    if attribute == "_switch_key_after_commit":
        # The Mac holds no usable key: it must not keep OLD over a store sealed under NEW.
        assert not crypto.key_matches(OLD)
        assert panic.is_locked()


async def test_a_failed_key_switch_locks_the_mac_until_the_new_key_arrives(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No party may seal under OLD into a NEW store; the phone's NEW key unlocks it."""
    _seed_all(sql_store, OLD)
    copy_resumes = probes["resume"]
    monkeypatch.setattr(main, "_switch_key_after_commit", _boom)

    assert (await _rotate(client, OLD, NEW)).status_code == 200

    assert panic.is_locked()
    assert not crypto.is_unlocked()
    assert not crypto.sealing_paused()
    assert probes["resume"] == copy_resumes  # the sync acceptor stays paused
    assert (await client.get("/v1/projects")).status_code == 503
    probe = await _confirm(client, NEW, probe=True)
    assert probe.status_code == 503
    assert probe.json()["error"]["code"] == "orchestrator_locked"
    with pytest.raises(crypto.SessionKeyUnavailableError):
        crypto.encrypt("must not seal")  # no key: refuse, never write plaintext

    monkeypatch.undo()
    assert (await _unlock(client, NEW)).status_code == 200
    assert crypto.key_matches(NEW)
    assert key_rotation.canary_opens(sql_store, NEW)
    assert (await client.get("/v1/projects")).status_code == 200
    assert (await _confirm(client, NEW, probe=True)).json() == {"status": "verified"}


async def test_a_failing_fallback_lock_still_sets_the_panic_lock(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the key switch AND crypto.lock fail, the panic flag still refuses and pauses."""
    _seed_all(sql_store, OLD)
    copy_resumes = probes["resume"]
    monkeypatch.setattr(main, "_switch_key_after_commit", _boom)
    monkeypatch.setattr(crypto, "lock", _boom)

    with caplog.at_level("ERROR"):
        response = await _rotate(client, OLD, NEW)

    assert response.status_code == 200
    assert response.json() == {"status": "rotated"}
    assert panic.is_locked()  # the old key is still held, but the flag refuses
    assert crypto.key_matches(OLD)
    assert probes["resume"] == copy_resumes  # the sync acceptor stays paused
    assert (await client.get("/v1/projects")).status_code == 503
    probe = await _confirm(client, NEW, probe=True)
    assert probe.status_code == 503
    assert probe.json()["error"]["code"] == "orchestrator_locked"
    assert _b64(NEW) not in caplog.text
    assert "sotto:enc:v1:" not in caplog.text

    monkeypatch.undo()
    assert (await _unlock(client, NEW)).status_code == 200
    assert not panic.is_locked()
    assert crypto.key_matches(NEW)
    assert (await client.get("/v1/projects")).status_code == 200


async def test_a_failing_step_before_the_commit_is_not_masked_by_a_failing_release(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rolled-back rotation keeps its own 500 even when the release steps also fail."""
    _seed_all(sql_store, OLD)
    monkeypatch.setattr(main, "_resume_sync_acceptor", _boom)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise key_rotation.RotationFailedError("boom")

    monkeypatch.setattr(key_rotation, "rotate_store", refuse)
    response = await _rotate(client, OLD, NEW)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "rotation_failed"


# --- The non-deleting probe ---------------------------------------------------------------


async def test_probe_with_the_held_key_is_verified_and_keeps_the_copy(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    epochs, resumes = probes["epoch"], probes["resume"]

    response = await _confirm(client, NEW, probe=True)

    assert response.status_code == 200
    assert response.json() == {"status": "verified"}
    assert copy.exists()
    assert probes["epoch"] == epochs
    assert probes["resume"] == resumes
    assert (await _confirm(client, NEW, probe=False)).json() == {"status": "confirmed"}
    assert not copy.exists()


async def test_probe_with_the_wrong_key_is_a_mismatch_and_keeps_the_copy(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)

    for wrong in (OLD, OTHER):
        response = await _confirm(client, wrong, probe=True)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "key_mismatch"
        assert copy.exists()


async def test_probe_needs_the_key_to_open_the_live_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    sql_store.replace_canary(crypto.encrypt_with_key(OTHER, crypto.CANARY_PLAINTEXT))

    response = await _confirm(client, NEW, probe=True)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert copy.exists()


async def test_probe_needs_the_key_to_be_the_held_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    crypto.unlock(OLD)  # the canary opens under NEW, but this process holds OLD

    response = await _confirm(client, NEW, probe=True)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert copy.exists()


@pytest.mark.parametrize("body", [{"Probe": True}, {"probe": "no"}, {"probe": 1}, {"extra": 1}])
async def test_a_malformed_confirm_body_is_a_validation_error_not_a_delete(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    body: dict[str, object],
) -> None:
    copy = await _rotated_with_copy(client, sql_store)

    response = await client.post("/v1/rotate-key/confirm", json={"key": _b64(NEW), **body})

    assert response.status_code == 422
    assert copy.exists()


async def test_a_stale_sealing_pause_is_lifted_when_no_rotation_runs(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    """A failed resume must not answer rotation_in_progress for the life of the process."""
    _seed_all(sql_store, OLD)
    crypto.pause_sealing()
    assert not key_rotation.in_progress()

    assert key_rotation.lift_stale_sealing_pause() is True

    assert not crypto.sealing_paused()
    assert key_rotation.lift_stale_sealing_pause() is False  # nothing left to lift


async def test_a_sealing_pause_is_never_lifted_while_a_rotation_holds_the_gate(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    assert key_rotation.begin()
    try:
        crypto.pause_sealing()
        assert key_rotation.lift_stale_sealing_pause() is False
        assert crypto.sealing_paused()
    finally:
        key_rotation.end()
        crypto.resume_sealing()


async def test_a_refused_seal_with_a_stale_pause_lifts_it_so_the_retry_succeeds(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)
    crypto.pause_sealing()  # a stale pause: no rotation is running
    body = {"name": "q", "instructions": "sealed"}

    first = await client.post("/v1/projects", json=body)
    assert first.status_code == 503
    assert first.json()["error"]["code"] == "rotation_in_progress"
    assert not crypto.sealing_paused()

    assert (await client.post("/v1/projects", json=body)).status_code in (200, 201)


async def test_lifting_a_stale_pause_logs_one_line(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_all(sql_store, OLD)
    crypto.pause_sealing()  # a stale pause: no rotation is running
    body = {"name": "q", "instructions": "sealed"}

    with caplog.at_level("INFO"):
        assert (await client.post("/v1/projects", json=body)).status_code == 503
        assert (await client.post("/v1/projects", json=body)).status_code in (200, 201)

    lifted = [r for r in caplog.records if "left over from a rotation" in r.getMessage()]
    assert len(lifted) == 1


async def test_probe_during_a_rotation_is_refused(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    started, release = _blocking_rewrite(sql_store, monkeypatch)
    rotation = asyncio.create_task(_rotate(client, NEW, OTHER))
    assert await asyncio.to_thread(started.wait, 10)

    response = await _confirm(client, NEW, probe=True)
    release.set()
    await rotation

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rotation_in_progress"
    assert copy.exists()


async def test_probe_with_a_malformed_key_is_invalid_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _seed_all(sql_store, OLD)

    response = await _confirm(client, "not base64!!", probe=True)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_key"


async def test_probe_is_refused_while_locked(
    client: httpx.AsyncClient, sql_store: SqlChatStore
) -> None:
    _seed_all(sql_store, OLD)
    panic.lock()

    response = await _confirm(client, OLD, probe=True)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "orchestrator_locked"


# --- A mixed store: one retired key must not outvote the canary ---------------------------


def _mixed_store(store: SqlChatStore) -> None:
    """Seal a store under NEW with its canary, then add one project row under OLD."""
    _seed_all(store, NEW)
    crypto.unlock(OLD)
    store.create_project("stray", instructions="sealed under the retired key")
    crypto.lock()


async def test_a_mixed_store_refuses_the_retired_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _mixed_store(sql_store)
    canary = sql_store.read_canary()
    panic._locked = True

    response = await _unlock(client, OLD)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_mismatch"
    assert sql_store.read_canary() == canary
    assert not crypto.is_unlocked()


async def test_a_mixed_store_opens_under_the_canary_key(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _mixed_store(sql_store)
    panic._locked = True

    assert (await _unlock(client, NEW)).status_code == 200
    assert key_rotation.canary_opens(sql_store, NEW)


async def test_the_retired_key_unlock_keeps_the_pre_rotation_copy(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    copy = await _rotated_with_copy(client, sql_store)
    crypto.unlock(OLD)
    sql_store.create_project("stray", instructions="sealed under the retired key")
    crypto.lock()
    panic._locked = True

    response = await _unlock(client, OLD)

    assert response.status_code == 409
    assert copy.exists()
    assert key_rotation.canary_opens(sql_store, NEW)


async def test_a_keyless_unlock_drops_the_retired_key_over_a_mixed_store(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _mixed_store(sql_store)
    crypto.unlock(OLD)
    panic._locked = True

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "key_required"
    assert not crypto.is_unlocked()


def test_startup_drops_the_retired_env_key_over_a_mixed_store(sql_store: SqlChatStore) -> None:
    _mixed_store(sql_store)
    crypto.unlock(OLD)

    main._open_stores()

    assert not crypto.is_unlocked()


def test_startup_keeps_the_current_key_over_a_pre_canary_mixed_store(
    sql_store: SqlChatStore,
) -> None:
    """A missing or non-envelope canary uses the adoption rule: any opening sample keeps the key.

    The store holds rows under two keys and no usable canary (a key change made without a
    rotation). Unlock adopts on any opening sample, so startup must keep the held key too.
    """
    _mixed_store(sql_store)
    sql_store.replace_canary("not an envelope")
    crypto.unlock(NEW)

    main._open_stores()

    assert crypto.key_matches(NEW)


def test_startup_keeps_the_current_key_over_a_mixed_store_with_no_canary(
    sql_store: SqlChatStore,
) -> None:
    _mixed_store(sql_store)
    with sql_store._session_factory() as session, session.begin():
        session.execute(text("DELETE FROM store_canary"))
    crypto.unlock(NEW)

    main._open_stores()

    assert crypto.key_matches(NEW)


async def test_a_keyless_unlock_keeps_the_current_key_over_a_pre_canary_mixed_store(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    _mixed_store(sql_store)
    sql_store.replace_canary("not an envelope")
    crypto.unlock(NEW)
    panic._locked = True

    response = await client.post("/v1/unlock", json={})

    assert response.status_code == 200
    assert crypto.key_matches(NEW)


def test_a_well_formed_canary_that_opens_under_the_key_is_never_stale(
    sql_store: SqlChatStore,
) -> None:
    """A canary that authenticates under the held key vouches for it, whatever it decrypts to.

    ``prove_offered_key`` accepts such a key (GCM is the proof), and a good install must
    not be locked out by a stricter check at startup.
    """
    _seed_all(sql_store, NEW)  # no sealed row opens under OLD, so only the canary can vouch
    odd = crypto.encrypt_with_key(OLD, "some other plaintext")
    sql_store.replace_canary(odd)
    crypto.unlock(OLD)

    assert not key_rotation.held_key_is_stale(sql_store)
    unlock_check.prove_offered_key(sql_store, OLD)
    assert sql_store.read_canary() == odd


def test_a_mixed_store_the_newest_rows_hide_is_still_refused_the_retired_key(
    sql_store: SqlChatStore,
) -> None:
    """A healthy NEW canary, one NEW row, then 8 newer OLD rows: OLD must still be refused."""
    crypto.configure(enabled=True)
    crypto.unlock(NEW)
    sql_store.create_project("first", instructions="sealed under the current key")
    crypto.lock()
    crypto.unlock(OLD)
    for n in range(8):
        time.sleep(0.01)
        sql_store.create_project(f"old{n}", instructions=f"sealed under the retired key {n}")
    crypto.lock()
    canary = crypto.encrypt_with_key(NEW, crypto.CANARY_PLAINTEXT)
    sql_store.write_canary(canary)

    with pytest.raises(unlock_check.KeyMismatchError):
        unlock_check.prove_offered_key(sql_store, OLD)
    assert sql_store.read_canary() == canary


async def test_a_repair_race_with_a_rotation_answers_409_at_the_route(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rotation that begins after the proof read its samples is the documented 409."""
    _seed_all(sql_store, OLD)
    damaged = _flip_a_body_byte(sql_store.read_canary() or "")
    sql_store.replace_canary(damaged)
    crypto.lock()
    panic._locked = True
    real = sql_store.sealed_samples

    def samples_then_a_rotation_begins() -> list[str]:
        found = real()
        key_rotation._active = True
        return found

    monkeypatch.setattr(sql_store, "sealed_samples", samples_then_a_rotation_begins)

    response = await _unlock(client, OLD)
    key_rotation._active = False

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rotation_in_progress"
    assert response.headers["retry-after"]
    assert sql_store.read_canary() == damaged
    assert panic.is_locked()
    assert not crypto.is_unlocked()


async def test_deleting_the_canary_row_recovers_a_mixed_store_with_a_corrupted_canary(
    client: httpx.AsyncClient, sql_store: SqlChatStore, probes: dict[str, int]
) -> None:
    """No key opens a corrupted canary plus every sample of a mixed store; the row goes."""
    _mixed_store(sql_store)
    sql_store.replace_canary(_flip_a_body_byte(sql_store.read_canary() or ""))
    panic._locked = True
    assert (await _unlock(client, NEW)).status_code == 409
    assert (await _unlock(client, OLD)).status_code == 409
    with sql_store._session_factory() as session, session.begin():
        session.execute(text("DELETE FROM store_canary"))

    assert (await _unlock(client, NEW)).status_code == 200
    assert key_rotation.canary_opens(sql_store, NEW)


async def test_a_repair_does_not_run_once_a_rotation_has_begun(
    client: httpx.AsyncClient,
    sql_store: SqlChatStore,
    probes: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The canary swap re-checks the rotation flag, so no repair lands in a rotation."""
    _seed_all(sql_store, OLD)
    damaged = _flip_a_body_byte(sql_store.read_canary() or "")
    sql_store.replace_canary(damaged)
    crypto.configure(enabled=True)
    real = sql_store.sealed_samples

    def samples_then_a_rotation_begins() -> list[str]:
        found = real()
        key_rotation._active = True
        return found

    monkeypatch.setattr(sql_store, "sealed_samples", samples_then_a_rotation_begins)

    with pytest.raises(key_rotation.RotationInProgressError):
        unlock_check.prove_offered_key(sql_store, OLD)
    key_rotation._active = False
    assert sql_store.read_canary() == damaged
