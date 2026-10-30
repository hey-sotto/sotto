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
from orchestrator.tools import TOOL_REGISTRY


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


@pytest.fixture(autouse=True)
def dispatcher_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the process a tool dispatcher, since policy is only effective where one runs."""
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", object())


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


async def test_write_through_rejects_a_phone_tool_on_at_project_scope(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A phone tool can only be turned off per project, the same rule PATCH enforces."""
    project = isolated_store.create_project("P")

    resp = await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "send_sms",
            "enabled": True,
            "scope": "project",
            "scope_id": project.id,
        },
    )

    assert resp.status_code == 422
    error = _error(resp.json())
    assert error["code"] == "invalid_tool_policy"
    assert "phone tools" in error["message"]
    assert "turned off" in error["message"]
    assert isolated_store.get_tool_policy("send_sms", "project", project.id) is None


async def test_write_through_rejects_a_phone_tool_on_at_chat_scope(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """Phone tools turn on only globally, so a chat-scope "on" is refused too."""
    chat = isolated_store.create_chat(title="c")

    resp = await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "send_sms",
            "enabled": True,
            "scope": "chat",
            "scope_id": chat.id,
        },
    )

    assert resp.status_code == 422
    assert _error(resp.json())["code"] == "invalid_tool_policy"
    assert isolated_store.get_tool_policy("send_sms", "chat", chat.id) is None


async def test_write_through_accepts_a_phone_tool_off_at_chat_scope(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat = isolated_store.create_chat(title="c")

    resp = await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "send_sms",
            "enabled": False,
            "scope": "chat",
            "scope_id": chat.id,
        },
    )

    assert resp.status_code == 200, resp.text


async def test_write_through_accepts_a_phone_tool_off_at_project_scope(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = isolated_store.create_project("P")

    resp = await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "send_sms",
            "enabled": False,
            "scope": "project",
            "scope_id": project.id,
        },
    )

    assert resp.status_code == 200, resp.text
    assert isolated_store.project_tool_overrides(project.id) == {"send_sms": False}


# --- GET /v1/tools/policy (tools.md 4.4) -----------------------------------


def _by_name(body: dict) -> dict[str, dict]:
    return {entry["name"]: entry for entry in body["tools"]}


async def test_policy_read_global_reports_rows_and_effective(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOTTO_SEARXNG_URL", "http://searx.test")
    isolated_store.set_tool_policy("send_sms", "global", None, True, confirm="always")
    isolated_store.set_tool_policy("set_timer", "global", None, False)
    isolated_store.set_tool_policy("web_search", "global", None, True)

    resp = await client.get("/v1/tools/policy", params={"scope": "global"})

    assert resp.status_code == 200, resp.text
    tools = _by_name(resp.json())
    assert [entry["name"] for entry in resp.json()["tools"]] == [t.name for t in TOOL_REGISTRY]
    assert tools["send_sms"] == {
        "name": "send_sms",
        "executor": "phone",
        "row": {"enabled": True, "confirm": "always"},
        "effective": True,
    }
    assert tools["set_timer"]["row"] == {"enabled": False, "confirm": None}
    assert tools["set_timer"]["effective"] is False
    assert tools["web_search"]["executor"] == "mac"
    assert tools["web_search"]["effective"] is True
    # No row: off by default, and the answer says there is no row.
    assert tools["place_call"]["row"] is None
    assert tools["place_call"]["effective"] is False


async def test_policy_read_reports_a_withheld_web_search_as_not_effective(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SOTTO_SEARXNG_URL", raising=False)
    isolated_store.set_tool_policy("web_search", "global", None, True)

    resp = await client.get("/v1/tools/policy", params={"scope": "global"})

    web_search = _by_name(resp.json())["web_search"]
    assert web_search["row"] == {"enabled": True, "confirm": None}
    assert web_search["effective"] is False


async def test_policy_read_reports_nothing_effective_without_a_dispatcher(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", None)
    isolated_store.set_tool_policy("send_sms", "global", None, True)

    resp = await client.get("/v1/tools/policy", params={"scope": "global"})

    tools = _by_name(resp.json())
    assert tools["send_sms"]["row"] == {"enabled": True, "confirm": None}
    assert tools["send_sms"]["effective"] is False
    assert not any(entry["effective"] for entry in resp.json()["tools"])


async def test_policy_read_defaults_to_global_scope(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/tools/policy")

    assert resp.status_code == 200
    assert len(resp.json()["tools"]) == len(TOOL_REGISTRY)


async def test_policy_read_project_reports_inherited_effective(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOTTO_SEARXNG_URL", "http://searx.test")
    project = isolated_store.create_project("P")
    other = isolated_store.create_project("Other")
    isolated_store.set_tool_policy("send_sms", "global", None, True)
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    isolated_store.set_tool_policy("web_search", "global", None, False)
    isolated_store.set_tool_policy("set_timer", "project", project.id, False)
    isolated_store.set_tool_policy("web_search", "project", project.id, True, confirm="never")
    isolated_store.set_tool_policy("send_sms", "project", other.id, False)

    resp = await client.get("/v1/tools/policy", params={"scope": "project", "scope_id": project.id})

    assert resp.status_code == 200, resp.text
    tools = _by_name(resp.json())
    # Global on, no project row: inherited.
    assert tools["send_sms"]["row"] is None
    assert tools["send_sms"]["effective"] is True
    # A project row narrows a phone tool.
    assert tools["set_timer"]["row"] == {"enabled": False, "confirm": None}
    assert tools["set_timer"]["effective"] is False
    # A project row widens a Mac tool.
    assert tools["web_search"]["row"] == {"enabled": True, "confirm": "never"}
    assert tools["web_search"]["effective"] is True


async def test_policy_read_project_ignores_an_on_row_for_a_phone_tool(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """A project-scope "on" for a phone tool cannot widen it past the global grant."""
    project = isolated_store.create_project("P")
    isolated_store.set_tool_policy("place_call", "project", project.id, True)

    resp = await client.get("/v1/tools/policy", params={"scope": "project", "scope_id": project.id})

    place_call = _by_name(resp.json())["place_call"]
    assert place_call["row"] == {"enabled": True, "confirm": None}
    assert place_call["effective"] is False


async def test_policy_read_rejects_chat_scope(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/tools/policy", params={"scope": "chat", "scope_id": "c1"})

    assert resp.status_code == 422
    assert _error(resp.json())["code"] == "invalid_tool_policy"


async def test_policy_read_rejects_bare_chat_scope_with_the_chat_message(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.get("/v1/tools/policy", params={"scope": "chat"})

    assert resp.status_code == 422
    error = _error(resp.json())
    assert error["code"] == "invalid_tool_policy"
    assert "chat scope is not readable here" in error["message"]


async def test_policy_read_rejects_scope_id_mismatch(client: httpx.AsyncClient) -> None:
    missing = await client.get("/v1/tools/policy", params={"scope": "project"})
    extra = await client.get("/v1/tools/policy", params={"scope": "global", "scope_id": "p1"})

    assert missing.status_code == 422
    assert _error(missing.json())["code"] == "invalid_tool_policy"
    assert extra.status_code == 422
    assert _error(extra.json())["code"] == "invalid_tool_policy"


async def test_policy_read_unknown_project_is_404(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/tools/policy", params={"scope": "project", "scope_id": "nope"})

    assert resp.status_code == 404
