# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the tool-policy write-through REST surface (tools.md section 4).

These exercise ``PUT /v1/tools/policy``, the interim data-plane binding of the
phone's policy write-through: the phone owns the Tools-screen toggles in its
DataStore mirror and writes each edit through to the Mac canonical ``tool_policy``
store, which is the source of truth (tools.md 4.1). The route runs against both the
in-memory and the migrated SQLite store so the persistence is exercised end to end.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.main import app
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(params=["memory", "sqlite"], autouse=True)
def isolated_store(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[ChatStore]:
    """Swap the process store for a fresh, isolated one per test and backend."""
    if request.param == "memory":
        fresh: ChatStore = build_store("memory")
    else:
        db = tmp_path_factory.mktemp("policy") / "policy.db"
        fresh = build_store(f"sqlite+pysqlite:///{db}")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    yield fresh


def _error(body: dict) -> dict:
    assert "error" in body, body
    return body["error"]


async def test_write_through_persists_a_global_toggle(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "send_sms", "enabled": True, "updated_at": 1000.0},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tool_name"] == "send_sms"
    assert body["scope"] == "global"
    assert body["scope_id"] is None
    assert body["enabled"] is True
    assert body["updated_at"] == 1000.0

    # The row is in the canonical store, so the two-tier split sees the same switch.
    stored = isolated_store.get_tool_policy("send_sms", "global", None)
    assert stored is not None
    assert stored.enabled is True


async def test_write_through_upserts_on_repeat(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": True, "updated_at": 1.0},
    )
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": False, "updated_at": 2.0},
    )
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False
    assert len(isolated_store.list_tool_policies()) == 1


async def test_write_through_is_last_write_wins_on_updated_at(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    # A newer edit wins; a stale edit (older timestamp) does not clobber it.
    await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": True, "updated_at": 10.0},
    )
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": False, "updated_at": 5.0},
    )
    assert resp.status_code == 200
    # The stale write is rejected in favor of the newer stored row.
    assert resp.json()["enabled"] is True
    assert resp.json()["updated_at"] == 10.0
    stored = isolated_store.get_tool_policy("set_timer", "global", None)
    assert stored is not None
    assert stored.enabled is True


async def test_write_through_rejects_unknown_tool(client: httpx.AsyncClient) -> None:
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "not_a_real_tool", "enabled": True},
    )
    assert resp.status_code == 422
    assert _error(resp.json())["code"] == "unknown_tool"


async def test_write_through_rejects_an_unbuilt_tool(client: httpx.AsyncClient) -> None:
    """knowledge_search is declared but unbuilt, so it takes no policy (6.3)."""
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "knowledge_search", "enabled": True},
    )
    assert resp.status_code == 422
    assert _error(resp.json())["code"] == "unknown_tool"


async def test_write_through_rejects_global_scope_with_scope_id(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "send_sms",
            "enabled": True,
            "scope": "global",
            "scope_id": "proj_1",
        },
    )
    assert resp.status_code == 422


async def test_write_through_accepts_a_confirm_override(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "read_clipboard", "enabled": True, "confirm": "always"},
    )
    assert resp.status_code == 200
    assert resp.json()["confirm"] == "always"


async def test_write_through_preserves_an_existing_confirm_override(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    # A later plain enable/disable toggle (no confirm named) must not clear an existing
    # escalation back to the tier default (tools.md 4.2/5: no silent downgrade).
    await client.put(
        "/v1/tools/policy",
        json={"tool_name": "read_clipboard", "enabled": True, "confirm": "always"},
    )
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "read_clipboard", "enabled": False},
    )
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False
    assert resp.json()["confirm"] == "always"
    stored = isolated_store.get_tool_policy("read_clipboard", "global", None)
    assert stored is not None
    assert stored.confirm == "always"
