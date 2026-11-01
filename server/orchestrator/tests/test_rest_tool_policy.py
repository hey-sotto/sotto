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

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest

from orchestrator.main import app
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore
from orchestrator.sync import Change
from orchestrator.sync_acceptor import SyncAcceptor
from orchestrator.tool_projection import _publish_lock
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


# --- PUT through the change log (sync.md 7.4) ------------------------------


async def test_put_global_publishes_and_projects(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """With sync on, a global write is a Mac-authored log record, projected onto the row."""
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "web_search", "enabled": True, "updated_at": 1_790_000_000.5},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is True
    assert resp.json()["updated_at"] == 1_790_000_000.5
    record = synced_mac.hub.store.get("tool:global:web_search")
    assert record is not None
    assert record.updated_by == synced_mac.mac_device_id
    assert record.updated_at == 1_790_000_000_500
    assert record.fields == {
        "tool_id": "web_search",
        "scope": "global",
        "enabled": True,
        "confirm": "default",
    }
    row = isolated_store.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert row.enabled is True
    assert row.updated_at == 1_790_000_000.5


async def test_put_without_confirm_keeps_existing_confirm(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """A plain switch carries the log record's confirm, so an escalation survives it."""
    await client.put(
        "/v1/tools/policy",
        json={"tool_name": "read_clipboard", "enabled": True, "confirm": "always"},
    )
    resp = await client.put(
        "/v1/tools/policy", json={"tool_name": "read_clipboard", "enabled": False}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False
    assert resp.json()["confirm"] == "always"
    record = synced_mac.hub.store.get("tool:global:read_clipboard")
    assert record is not None and record.fields is not None
    assert record.fields["confirm"] == "always"
    assert record.fields["enabled"] is False
    row = isolated_store.get_tool_policy("read_clipboard", "global", None)
    assert row is not None and row.confirm == "always"


async def test_put_chat_scope_writes_directly(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """The wire has no chat scope, so a chat row is written straight to the store."""
    chat = isolated_store.create_chat(title="c")

    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "web_search", "enabled": True, "scope": "chat", "scope_id": chat.id},
    )

    assert resp.status_code == 200, resp.text
    assert isolated_store.get_tool_policy("web_search", "chat", chat.id) is not None
    assert synced_mac.hub.store.head() == 0


async def test_put_project_scope_publishes_a_project_record(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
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
    record = synced_mac.hub.store.get(f"tool:{project.id}:send_sms")
    assert record is not None and record.fields is not None
    assert record.fields["enabled"] is False
    assert isolated_store.project_tool_overrides(project.id) == {"send_sms": False}


async def test_put_project_scope_for_an_unknown_project_is_404(
    client: httpx.AsyncClient, synced_mac: SyncAcceptor
) -> None:
    resp = await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "web_search",
            "enabled": False,
            "scope": "project",
            "scope_id": "6f1c2a8e-0000-4000-8000-000000000000",
        },
    )

    assert resp.status_code == 404
    assert synced_mac.hub.store.head() == 0


async def test_put_stale_stamp_returns_the_logged_winner(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """Last-write-wins is the log's: an older stamped edit gets the newer row back."""
    await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": True, "updated_at": 10.0},
    )
    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": False, "updated_at": 5.0},
    )

    assert resp.status_code == 200
    assert resp.json()["enabled"] is True
    assert resp.json()["updated_at"] == 10.0
    record = synced_mac.hub.store.get("tool:global:set_timer")
    assert record is not None and record.updated_at == 10_000


async def test_put_without_a_timestamp_beats_a_newer_record(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """An unstamped Mac edit is always the newest write, even over a clock that runs ahead."""
    ahead = 4_000_000_000.0  # A phone clock decades fast.
    await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": True, "updated_at": ahead},
    )
    resp = await client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": False})

    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False
    record = synced_mac.hub.store.get("tool:global:set_timer")
    assert record is not None and record.updated_at == 4_000_000_000_001


async def test_put_older_than_a_tombstone_is_409(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """A stamped write that loses to a newer delete has no row to return."""
    await synced_mac.hub.publish(
        Change(
            entity="tool_toggle",
            id="tool:global:set_timer",
            op="delete",
            updated_at=20_000,
            updated_by="aa" * 32,
        )
    )

    resp = await client.put(
        "/v1/tools/policy",
        json={"tool_name": "set_timer", "enabled": True, "updated_at": 10.0},
    )

    assert resp.status_code == 409
    assert _error(resp.json())["code"] == "stale_tool_policy"
    assert isolated_store.get_tool_policy("set_timer", "global", None) is None


async def test_put_answers_sync_starting_before_the_mac_id_is_known(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """With a sidecar configured but not yet answering, nothing is written."""
    synced_mac._mac_device_id = None  # The sidecar has not said hello.

    resp = await client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": True})

    assert resp.status_code == 503
    assert _error(resp.json())["code"] == "sync_starting"
    assert isolated_store.get_tool_policy("set_timer", "global", None) is None
    assert synced_mac.hub.store.head() == 0


async def test_put_without_sync_writes_directly(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    """No sidecar socket means no sync: the row is written as before."""
    from orchestrator import main

    assert main.sync_acceptor is None
    resp = await client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": True})

    assert resp.status_code == 200
    assert isolated_store.get_tool_policy("set_timer", "global", None) is not None


PHONE = "aa" * 32


def _phone_toggle(tool: str, *, updated_at: int, enabled: bool, confirm: str) -> Change:
    """A phone-authored global ``tool_toggle`` upsert."""
    return Change(
        entity="tool_toggle",
        id=f"tool:global:{tool}",
        op="upsert",
        updated_at=updated_at,
        updated_by=PHONE,
        fields={"tool_id": tool, "scope": "global", "enabled": enabled, "confirm": confirm},
    )


async def test_put_keeps_an_escalation_a_phone_record_could_not_lower(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """The row kept ``always`` against a phone ``never``; a plain Mac switch keeps it too."""
    await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "read_clipboard",
            "enabled": True,
            "confirm": "always",
            "updated_at": 1.0,
        },
    )
    await synced_mac.hub.publish(
        _phone_toggle("read_clipboard", updated_at=2_000, enabled=False, confirm="never")
    )
    clamped = isolated_store.get_tool_policy("read_clipboard", "global", None)
    assert clamped is not None and clamped.confirm == "always"

    resp = await client.put(
        "/v1/tools/policy", json={"tool_name": "read_clipboard", "enabled": True}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["confirm"] == "always"
    record = synced_mac.hub.store.get("tool:global:read_clipboard")
    assert record is not None and record.fields is not None
    assert record.updated_by == synced_mac.mac_device_id
    assert record.fields["confirm"] == "always"
    row = isolated_store.get_tool_policy("read_clipboard", "global", None)
    assert row is not None and row.confirm == "always"


async def test_put_keeps_an_escalation_after_a_refused_phone_tombstone(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """The log says deleted but the row kept ``always``; a plain Mac switch keeps it."""
    await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "read_clipboard",
            "enabled": True,
            "confirm": "always",
            "updated_at": 1.0,
        },
    )
    await synced_mac.hub.publish(
        Change(
            entity="tool_toggle",
            id="tool:global:read_clipboard",
            op="delete",
            updated_at=2_000,
            updated_by=PHONE,
        )
    )
    kept = isolated_store.get_tool_policy("read_clipboard", "global", None)
    assert kept is not None and kept.confirm == "always"

    resp = await client.put(
        "/v1/tools/policy", json={"tool_name": "read_clipboard", "enabled": False}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["confirm"] == "always"
    record = synced_mac.hub.store.get("tool:global:read_clipboard")
    assert record is not None and record.fields is not None
    assert record.fields["confirm"] == "always"


async def test_concurrent_unstamped_puts_on_one_key_both_land_in_order(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """Two Mac switches at once never tie: the second one wins."""
    ahead = 4_000_000_000_000  # A phone record stamped decades ahead.
    await synced_mac.hub.publish(
        _phone_toggle("set_timer", updated_at=ahead, enabled=True, confirm="default")
    )

    first, second = await asyncio.gather(
        client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": False}),
        client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": True}),
    )

    assert first.status_code == second.status_code == 200
    assert first.json()["enabled"] is False
    assert second.json()["enabled"] is True
    record = synced_mac.hub.store.get("tool:global:set_timer")
    assert record is not None and record.fields is not None
    assert record.updated_at == ahead + 2
    assert record.fields["enabled"] is True


def _waiting_on(lock: asyncio.Lock) -> int:
    """How many tasks are queued on ``lock`` (CPython keeps them in ``_waiters``)."""
    return len(lock._waiters or ())  # type: ignore[attr-defined]


async def _until(condition: Callable[[], bool], what: str) -> None:
    """Poll until ``condition`` holds, failing loudly after five seconds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while not condition():
        if loop.time() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        await asyncio.sleep(0.005)


async def test_a_cancelled_put_still_orders_before_the_next_unstamped_put(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """A PUT whose caller left mid-publish keeps the key until its write lands.

    The hub finishes a publish whose caller was cancelled. The next unstamped write
    to the key must read that write's record and stamp past it, not tie with it.
    """
    hub = synced_mac.hub
    ahead = 4_000_000_000_000  # A phone record stamped decades ahead.
    await hub.publish(_phone_toggle("set_timer", updated_at=ahead, enabled=True, confirm="default"))

    async with hub.ordering():
        # The first write blocks inside the hub's publish, behind the ordering lock.
        first = asyncio.create_task(
            client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": False})
        )
        await _until(
            lambda: _waiting_on(hub._ordering) == 1,  # type: ignore[attr-defined]
            "the first write to queue on the hub's ordering lock",
        )
        first.cancel()  # The client disconnected mid-publish.
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(
            client.put("/v1/tools/policy", json={"tool_name": "set_timer", "enabled": True})
        )
        # The race needs the second write queued behind the first one's publish lock
        # while that write is still unfinished, not merely started after it.
        await _until(
            lambda: _waiting_on(_publish_lock()) == 1,
            "the second write to queue on the toggle publish lock",
        )
        pending = hub.store.get("tool:global:set_timer")
        assert pending is not None and pending.updated_at == ahead  # Nothing landed yet.

    resp = await asyncio.wait_for(second, 5.0)
    await hub.aclose()

    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is True
    record = hub.store.get("tool:global:set_timer")
    assert record is not None and record.fields is not None
    assert record.updated_at == ahead + 2
    assert record.fields["enabled"] is True
    row = isolated_store.get_tool_policy("set_timer", "global", None)
    assert row is not None and row.enabled is True


class _LateSidecar:
    """A stand-in sidecar client whose ``hello`` answers after a delay."""

    def __init__(self, delay: float) -> None:
        """Answer the Mac's id ``delay`` seconds after it is asked."""
        self._delay = delay

    async def own_device_id(self) -> str:
        """Answer the Mac's endpoint id, late."""
        await asyncio.sleep(self._delay)
        return "bb" * 32

    async def attach_stream(self, alpn: bytes) -> object:
        """Park forever, as an attach with no phone does."""
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        """Nothing to release."""


async def test_put_waits_for_the_mac_id_and_then_publishes(
    client: httpx.AsyncClient, isolated_store: ChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that arrives before the sidecar's hello waits for it, then goes through the log."""
    from orchestrator import main, rest
    from orchestrator.sync_engine import SyncHub
    from orchestrator.sync_store import InMemorySyncStore

    log = InMemorySyncStore()
    holder: dict[str, SyncAcceptor] = {}

    async def project(change: Change) -> None:
        await holder["acceptor"].project(change)

    acceptor = SyncAcceptor(
        lambda: _LateSidecar(0.3),  # type: ignore[arg-type, return-value]
        log,
        SyncHub(log, on_applied=project),
        isolated_store,
    )
    holder["acceptor"] = acceptor
    monkeypatch.setattr(main, "sync_acceptor", acceptor)
    monkeypatch.setattr(rest, "SYNC_START_WAIT_S", 3.0)
    await acceptor.start()
    try:
        started = asyncio.get_running_loop().time()
        resp = await client.put(
            "/v1/tools/policy", json={"tool_name": "set_timer", "enabled": True}
        )
        waited = asyncio.get_running_loop().time() - started
    finally:
        await acceptor.aclose()

    assert resp.status_code == 200, resp.text
    assert 0.2 < waited < 3.0
    record = log.get("tool:global:set_timer")
    assert record is not None and record.updated_by == "bb" * 32
    assert isolated_store.get_tool_policy("set_timer", "global", None) is not None


async def test_put_gives_up_on_a_mac_id_that_does_not_arrive(
    client: httpx.AsyncClient, isolated_store: ChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orchestrator import main, rest
    from orchestrator.sync_engine import SyncHub
    from orchestrator.sync_store import InMemorySyncStore

    log = InMemorySyncStore()
    acceptor = SyncAcceptor(
        lambda: _LateSidecar(60.0),  # type: ignore[arg-type, return-value]
        log,
        SyncHub(log),
        isolated_store,
    )
    monkeypatch.setattr(main, "sync_acceptor", acceptor)
    monkeypatch.setattr(rest, "SYNC_START_WAIT_S", 0.1)
    await acceptor.start()
    try:
        resp = await client.put(
            "/v1/tools/policy", json={"tool_name": "set_timer", "enabled": True}
        )
    finally:
        await acceptor.aclose()

    assert resp.status_code == 503
    assert _error(resp.json())["code"] == "sync_starting"
    assert log.head() == 0
    assert isolated_store.get_tool_policy("set_timer", "global", None) is None
