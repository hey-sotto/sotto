# SPDX-License-Identifier: AGPL-3.0-or-later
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
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Text, cast, select, text

from orchestrator import crypto, key_rotation, main, panic
from orchestrator import sql_store as sql_store_module
from orchestrator.models import Chat as ChatRow
from orchestrator.models import Memory, PermissionGrant, SyncRecord, ToolInvocation
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import InMemoryChatStore, Message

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
    """Seal one row in each of the nine sealed columns under ``key``, hold it, add a canary."""
    crypto.configure(enabled=True)
    crypto.unlock(key)
    project = store.create_project("p", instructions="sealed instructions")
    chat = store.create_chat(project_id=project.id, title="sealed title")
    store.append_message(chat.id, Message(role="user", content="sealed body"))
    store.add_note(project.id, None, "sealed note")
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
    assert len(sealed) == len(_envelopes(before)) == 10  # nine columns plus the canary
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
