# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the panic lock/unlock HTTP surface and its request gate (issue #312).

``POST /v1/lock`` drops the key, closes the stores, and locks the orchestrator;
thereafter every non-control turn is refused with a 503 ``orchestrator_locked``
envelope and ``/health/ready`` reports the lock, until ``POST /v1/unlock`` lifts it.
The control plane is exempt from the peer-header backstop because the local mac-app
supervisor drives it with no iroh peer identity.
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator import crypto, panic
from orchestrator.main import app


@pytest.fixture(autouse=True)
def _fresh_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test its own in-memory store.

    Each test unlocks with its own random key, and an encrypted unlock writes or checks
    the store canary, so a store shared across tests would answer 409 key_mismatch to
    the second key.
    """
    from orchestrator.sql_store import build_store

    monkeypatch.setattr("orchestrator.main.store", build_store("memory"))
    monkeypatch.setattr("orchestrator.main._default_project_id", None)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def _leave_unlocked() -> Iterator[None]:
    """Guarantee the process is unlocked and un-encrypted after each test.

    A lock leaking out of one test would 503 every later test, so teardown clears
    the crypto state first (disabling encryption) and then lifts any lock.
    """
    yield
    crypto.reset_for_test()
    if panic.is_locked():
        panic.unlock()


async def test_lock_then_turns_are_refused_until_unlock(client: httpx.AsyncClient) -> None:
    """After lock, a store-touching turn is 503 locked; unlock restores service."""
    # A normal request is served before the lock.
    assert (await client.get("/v1/projects")).status_code == 200

    lock = await client.post("/v1/lock")
    assert lock.status_code == 200
    assert lock.json() == {"status": "locked"}

    refused = await client.get("/v1/projects")
    assert refused.status_code == 503
    error = refused.json()["error"]
    assert error["code"] == "orchestrator_locked"
    assert error["type"] == "service_unavailable"

    unlock = await client.post("/v1/unlock", json={})
    assert unlock.status_code == 200
    assert unlock.json() == {"status": "unlocked"}

    assert (await client.get("/v1/projects")).status_code == 200


async def test_ready_reports_locked(client: httpx.AsyncClient) -> None:
    """``/health/ready`` returns the locked envelope while the orchestrator is locked."""
    await client.post("/v1/lock")

    ready = await client.get("/health/ready")

    assert ready.status_code == 503
    assert ready.json()["error"]["code"] == "orchestrator_locked"


async def test_health_liveness_stays_ok_while_locked(client: httpx.AsyncClient) -> None:
    """Plain liveness answers even while locked: the process is up, just refusing turns."""
    await client.post("/v1/lock")

    health = await client.get("/health")

    assert health.status_code == 200
    assert health.json()["status"] == "ok"


async def test_lock_is_idempotent_over_http(client: httpx.AsyncClient) -> None:
    """Locking twice stays locked and still returns 200."""
    assert (await client.post("/v1/lock")).status_code == 200
    second = await client.post("/v1/lock")
    assert second.status_code == 200
    assert panic.is_locked() is True


async def test_unlock_requires_key_under_encryption(client: httpx.AsyncClient) -> None:
    """With encryption on and no key held, unlock is a 400 and stays locked."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    await client.post("/v1/lock")

    refused = await client.post("/v1/unlock", json={})

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "key_required"
    assert panic.is_locked() is True


async def test_unlock_with_key_restores_service_under_encryption(
    client: httpx.AsyncClient,
) -> None:
    """A valid base64 key lifts the lock and holds the key again."""
    crypto.configure(enabled=True)
    key = crypto.generate_key()
    crypto.unlock(key)
    await client.post("/v1/lock")
    assert crypto.is_unlocked() is False

    key_b64 = base64.b64encode(key).decode("ascii")
    unlock = await client.post("/v1/unlock", json={"key": key_b64})

    assert unlock.status_code == 200
    assert crypto.is_unlocked() is True
    assert panic.is_locked() is False


async def test_unlock_rejects_a_malformed_key(client: httpx.AsyncClient) -> None:
    """A key that is not 32 bytes is a 400 invalid_key."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    await client.post("/v1/lock")

    short = base64.b64encode(b"too-short").decode("ascii")
    refused = await client.post("/v1/unlock", json={"key": short})

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "invalid_key"


async def test_lock_control_plane_is_exempt_from_peer_header(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor reaches lock/unlock on loopback with no X-Sotto-Peer header."""
    # Require the peer header (the production posture); the control plane must still
    # be reachable because the local supervisor carries no iroh peer identity.
    monkeypatch.setattr("orchestrator.main.require_peer_header", lambda: True)

    # A non-control path without the peer header is rejected as before the change.
    assert (await client.get("/v1/projects")).status_code == 403

    # Lock and unlock are exempt: the supervisor drives them with no peer header.
    assert (await client.post("/v1/lock")).status_code == 200
    assert (await client.post("/v1/unlock", json={})).status_code == 200


async def test_encrypted_store_booted_without_a_key_reports_locked(
    client: httpx.AsyncClient,
) -> None:
    """Encryption on with no key held is locked: readiness and a normal route 503."""
    crypto.configure(enabled=True)

    ready = await client.get("/health/ready")
    refused = await client.get("/v1/projects")

    assert ready.status_code == 503
    assert ready.json()["error"]["code"] == "orchestrator_locked"
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "orchestrator_locked"
    assert (await client.get("/health")).status_code == 200


async def test_encrypted_store_booted_with_a_key_is_not_locked(
    client: httpx.AsyncClient,
) -> None:
    """Encryption on with a key held at boot (dev ``SOTTO_STORE_KEY``) serves normally."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())

    assert panic.is_locked() is False
    assert (await client.get("/v1/projects")).status_code == 200


async def test_unencrypted_store_is_never_locked_at_boot(client: httpx.AsyncClient) -> None:
    """Encryption off with no key is the ordinary unlocked posture."""
    crypto.configure(enabled=False)

    assert panic.is_locked() is False
    assert (await client.get("/v1/projects")).status_code == 200


async def test_unlock_with_a_key_clears_the_boot_lock(client: httpx.AsyncClient) -> None:
    """A phone-delivered key lifts the boot lock exactly as it lifts a panic."""
    crypto.configure(enabled=True)
    assert (await client.get("/v1/projects")).status_code == 503

    key_b64 = base64.b64encode(crypto.generate_key()).decode("ascii")
    unlock = await client.post("/v1/unlock", json={"key": key_b64})

    assert unlock.status_code == 200
    assert panic.is_locked() is False
    assert (await client.get("/v1/projects")).status_code == 200
    ready_after = await client.get("/health/ready")
    assert ready_after.json().get("error", {}).get("code") != "orchestrator_locked"


async def test_unlock_without_a_key_keeps_the_boot_lock(client: httpx.AsyncClient) -> None:
    """Unlocking a booted-locked encrypted store with no key is a 400 and stays locked."""
    crypto.configure(enabled=True)

    refused = await client.post("/v1/unlock", json={})

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "key_required"
    assert panic.is_locked() is True


async def test_retention_sweep_stands_down_while_booted_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The memory sweeper never touches the store while an encrypted store has no key."""
    import asyncio
    import contextlib

    from orchestrator import main

    calls: list[float] = []

    class _Store:
        def sweep_retention(self, now: float, config: object = None) -> object:
            calls.append(now)
            raise AssertionError("the sweep must not run while locked")

    monkeypatch.setattr(main, "memory_store", _Store())
    crypto.configure(enabled=True)

    task = asyncio.create_task(main._retention_sweep_loop(0.001))
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert calls == []


async def test_audit_sweep_stands_down_while_booted_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The audit sweeper never prunes while an encrypted store has no key."""
    import asyncio
    import contextlib

    from orchestrator import main

    class _Log:
        def prune(self, cutoff: float) -> int:
            raise AssertionError("the prune must not run while locked")

    monkeypatch.setattr(main, "_audit_log", _Log())
    crypto.configure(enabled=True)

    task = asyncio.create_task(main._audit_sweep_loop(0.001, 60.0))
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
