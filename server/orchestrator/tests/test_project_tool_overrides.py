# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Project tool overrides live as project-scope ``tool_policy`` rows.

``projects.tool_overrides`` (the JSON column) is no longer read or written. A
project's override map is derived from its ``scope='project'`` policy rows, and
``POST``/``PATCH /v1/projects`` write those rows, so the overrides a client sees are
exactly the rows a turn resolves (tools.md 4.2). A phone tool can only be turned off
per project, because ``tool.invoke`` carries no project for the phone to check.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import sqlalchemy as sa

from orchestrator import rest
from orchestrator.main import app
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore
from orchestrator.sync_acceptor import SyncAcceptor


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
        db = tmp_path_factory.mktemp("overrides") / "overrides.db"
        fresh = build_store(f"sqlite+pysqlite:///{db}")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    yield fresh


async def _create(client: httpx.AsyncClient, **body: object) -> dict:
    response = await client.post("/v1/projects", json={"name": "P", **body})
    assert response.status_code == 201, response.text
    return response.json()


async def test_patch_overrides_writes_rows(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = await _create(client)

    response = await client.patch(
        f"/v1/projects/{project['id']}", json={"tool_overrides": {"web_search": True}}
    )

    assert response.status_code == 200
    assert response.json()["tool_overrides"] == {"web_search": True}
    row = isolated_store.get_tool_policy("web_search", "project", project["id"])
    assert row is not None and row.enabled is True

    cleared = await client.patch(f"/v1/projects/{project['id']}", json={"tool_overrides": {}})

    assert cleared.json()["tool_overrides"] == {}
    assert isolated_store.get_tool_policy("web_search", "project", project["id"]) is None
    fetched = await client.get(f"/v1/projects/{project['id']}")
    assert fetched.json()["tool_overrides"] == {}


async def test_patch_overrides_is_a_replacement(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = await _create(client, tool_overrides={"web_search": True, "send_sms": False})

    response = await client.patch(
        f"/v1/projects/{project['id']}", json={"tool_overrides": {"place_call": False}}
    )

    assert response.json()["tool_overrides"] == {"place_call": False}
    assert isolated_store.get_tool_policy("web_search", "project", project["id"]) is None
    assert isolated_store.get_tool_policy("send_sms", "project", project["id"]) is None


async def test_patch_without_overrides_leaves_rows_alone(client: httpx.AsyncClient) -> None:
    project = await _create(client, tool_overrides={"web_search": True})

    response = await client.patch(f"/v1/projects/{project['id']}", json={"name": "Q"})

    assert response.json()["tool_overrides"] == {"web_search": True}


async def test_patch_phone_tool_on_is_rejected(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = await _create(client, tool_overrides={"web_search": True})

    response = await client.patch(
        f"/v1/projects/{project['id']}", json={"tool_overrides": {"send_sms": True}}
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_tool_policy"
    assert "phone tools" in error["message"]
    assert "turned off" in error["message"]
    # A rejected PATCH changes nothing: the old rows are intact.
    assert isolated_store.get_tool_policy("send_sms", "project", project["id"]) is None
    assert isolated_store.project_tool_overrides(project["id"]) == {"web_search": True}


async def test_patch_phone_tool_off_is_accepted(client: httpx.AsyncClient) -> None:
    project = await _create(client)

    response = await client.patch(
        f"/v1/projects/{project['id']}", json={"tool_overrides": {"send_sms": False}}
    )

    assert response.status_code == 200
    assert response.json()["tool_overrides"] == {"send_sms": False}


async def test_create_phone_tool_on_is_rejected(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    response = await client.post(
        "/v1/projects", json={"name": "P", "tool_overrides": {"send_sms": True}}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_tool_policy"
    assert isolated_store.list_projects().items == []


async def test_project_out_overrides_are_derived(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = await _create(client)
    # A row written by any other path (sync projection, the policy route) shows up.
    isolated_store.set_tool_policy("web_search", "project", project["id"], True)
    isolated_store.set_tool_policy("send_sms", "project", project["id"], False)
    # Rows at other scopes and for other projects do not.
    isolated_store.set_tool_policy("place_call", "global", None, True)
    other = await _create(client, name="Other")
    isolated_store.set_tool_policy("web_search", "project", other["id"], False)

    got = (await client.get(f"/v1/projects/{project['id']}")).json()
    listed = {p["id"]: p for p in (await client.get("/v1/projects")).json()["items"]}

    assert got["tool_overrides"] == {"web_search": True, "send_sms": False}
    assert listed[project["id"]]["tool_overrides"] == {"web_search": True, "send_sms": False}
    assert listed[other["id"]]["tool_overrides"] == {"web_search": False}


def test_project_tool_overrides_ignores_the_legacy_column(
    isolated_store: ChatStore,
) -> None:
    project = isolated_store.create_project("P")
    engine = getattr(isolated_store, "_engine", None)
    if engine is not None:
        with engine.begin() as connection:
            connection.execute(
                sa.text("UPDATE projects SET tool_overrides = :v WHERE id = :id"),
                {"v": json.dumps({"web_search": True}), "id": project.id},
            )

    assert isolated_store.project_tool_overrides(project.id) == {}


def test_project_delete_removes_override_rows(isolated_store: ChatStore) -> None:
    project = isolated_store.create_project("P", tool_overrides={"web_search": True})
    assert isolated_store.project_tool_overrides(project.id) == {"web_search": True}

    isolated_store.delete_project(project.id)

    assert isolated_store.get_tool_policy("web_search", "project", project.id) is None


async def test_create_unknown_tool_override_is_rejected(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    response = await client.post(
        "/v1/projects", json={"name": "P", "tool_overrides": {"not_a_real_tool": False}}
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "unknown_tool"
    assert "not_a_real_tool" in error["message"]
    assert error["param"] == "tool_overrides"
    assert isolated_store.list_projects().items == []


async def test_patch_unknown_tool_override_is_rejected(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = await _create(client, tool_overrides={"web_search": True})

    response = await client.patch(
        f"/v1/projects/{project['id']}", json={"tool_overrides": {"calendar": False}}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_tool"
    # A rejected PATCH changes nothing.
    assert isolated_store.project_tool_overrides(project["id"]) == {"web_search": True}


async def test_unbuilt_tool_override_is_rejected(client: httpx.AsyncClient) -> None:
    """knowledge_search is declared but unbuilt, so it is not a registered tool (6.3)."""
    response = await client.post(
        "/v1/projects", json={"name": "P", "tool_overrides": {"knowledge_search": True}}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_tool"


async def test_list_projects_reads_overrides_in_one_batch(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for index in range(3):
        await _create(client, name=f"P{index}", tool_overrides={"web_search": True})
    calls = {"single": 0, "many": 0}
    single = isolated_store.project_tool_overrides
    many = isolated_store.project_tool_overrides_many

    def counting_single(project_id: str) -> dict[str, bool]:
        calls["single"] += 1
        return single(project_id)

    def counting_many(project_ids: list[str]) -> dict[str, dict[str, bool]]:
        calls["many"] += 1
        return many(project_ids)

    monkeypatch.setattr(isolated_store, "project_tool_overrides", counting_single)
    monkeypatch.setattr(isolated_store, "project_tool_overrides_many", counting_many)

    response = await client.get("/v1/projects")

    items = response.json()["items"]
    assert len(items) == 3
    assert all(item["tool_overrides"] == {"web_search": True} for item in items)
    assert calls == {"single": 0, "many": 1}


# --- Through the change log (sync.md 7.4) ----------------------------------


def _live(acceptor: SyncAcceptor, project_id: str) -> dict[str, bool]:
    """The project's live ``tool_toggle`` records in the log, as tool to enabled."""
    prefix = f"tool:{project_id}:"
    return {
        change.id.removeprefix(prefix): bool((change.fields or {})["enabled"])
        for change in acceptor.hub.store.changes_since(0, 500, entity="tool_toggle")
        if change.id.startswith(prefix) and not change.is_delete
    }


async def test_create_overrides_publish_toggles(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    project = await _create(client, tool_overrides={"web_search": True})

    assert project["tool_overrides"] == {"web_search": True}
    assert _live(synced_mac, project["id"]) == {"web_search": True}


async def test_patch_overrides_publishes_toggles(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """A replacement publishes an upsert per kept tool and a tombstone per dropped one."""
    project = await _create(client)
    pid = project["id"]

    first = await client.patch(
        f"/v1/projects/{pid}", json={"tool_overrides": {"web_search": True, "set_timer": False}}
    )

    assert first.status_code == 200, first.text
    assert first.json()["tool_overrides"] == {"web_search": True, "set_timer": False}
    assert _live(synced_mac, pid) == {"web_search": True, "set_timer": False}
    record = synced_mac.hub.store.get(f"tool:{pid}:web_search")
    assert record is not None and record.updated_by == synced_mac.mac_device_id

    second = await client.patch(
        f"/v1/projects/{pid}", json={"tool_overrides": {"web_search": True}}
    )

    assert second.json()["tool_overrides"] == {"web_search": True}
    assert _live(synced_mac, pid) == {"web_search": True}
    dropped = synced_mac.hub.store.get(f"tool:{pid}:set_timer")
    assert dropped is not None and dropped.is_delete
    assert isolated_store.get_tool_policy("set_timer", "project", pid) is None


async def test_patch_overrides_keeps_a_kept_tools_confirm(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    project = await _create(client)
    pid = project["id"]
    await client.put(
        "/v1/tools/policy",
        json={
            "tool_name": "web_search",
            "enabled": False,
            "confirm": "always",
            "scope": "project",
            "scope_id": pid,
        },
    )

    await client.patch(f"/v1/projects/{pid}", json={"tool_overrides": {"web_search": True}})

    row = isolated_store.get_tool_policy("web_search", "project", pid)
    assert row is not None and row.enabled is True and row.confirm == "always"


async def test_patch_name_alone_publishes_nothing(
    client: httpx.AsyncClient, synced_mac: SyncAcceptor
) -> None:
    project = await _create(client, tool_overrides={"web_search": True})
    head = synced_mac.hub.store.head()

    await client.patch(f"/v1/projects/{project['id']}", json={"name": "Q"})

    assert synced_mac.hub.store.head() == head


async def test_project_delete_tombstones_its_toggles(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    """A delete leaves every one of the project's log records a Mac tombstone."""
    project = await _create(client, tool_overrides={"web_search": True, "send_sms": False})
    pid = project["id"]
    other = await _create(client, tool_overrides={"web_search": False})

    deleted = await client.delete(f"/v1/projects/{pid}")

    assert deleted.status_code == 204
    assert _live(synced_mac, pid) == {}
    for tool in ("web_search", "send_sms"):
        record = synced_mac.hub.store.get(f"tool:{pid}:{tool}")
        assert record is not None and record.is_delete
        assert record.updated_by == synced_mac.mac_device_id
    # What a phone pulls for the project is deletes only, so its mirror drops them.
    pulled = [
        change
        for change in synced_mac.hub.store.changes_since(0, 500, entity="tool_toggle")
        if change.id.startswith(f"tool:{pid}:")
    ]
    assert len(pulled) == 2
    assert all(change.is_delete for change in pulled)
    # Another project's toggles are untouched.
    assert _live(synced_mac, other["id"]) == {"web_search": False}


async def test_project_writes_answer_sync_starting_before_the_mac_id_is_known(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    project = await _create(client, tool_overrides={"web_search": True})
    synced_mac._mac_device_id = None  # The sidecar has not said hello.

    patched = await client.patch(
        f"/v1/projects/{project['id']}", json={"name": "Q", "tool_overrides": {}}
    )
    deleted = await client.delete(f"/v1/projects/{project['id']}")
    created = await client.post("/v1/projects", json={"name": "N", "tool_overrides": {}})

    assert [patched.status_code, deleted.status_code] == [503, 503]
    assert patched.json()["error"]["code"] == "sync_starting"
    # Nothing was written: not the name, not the rows, not the project's existence.
    kept = isolated_store.get_project(project["id"])
    assert kept is not None and kept.name == "P"
    assert isolated_store.project_tool_overrides(project["id"]) == {"web_search": True}
    # A create with no overrides writes no toggle, so it does not wait for sync.
    assert created.status_code == 201


def _lenient_client() -> httpx.AsyncClient:
    """A client that turns an unhandled server error into a 500, as a real server does."""
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_project_delete_tombstones_even_when_the_memory_sweep_fails(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    synced_mac: SyncAcceptor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tombstones go out before the sweep, so its 500 strands no live toggle."""
    project = await _create(client, tool_overrides={"web_search": True})
    pid = project["id"]

    def broken_sweep(project_id: str) -> None:
        raise RuntimeError("the memory store is down")

    monkeypatch.setattr(rest, "_forget_project_memories", broken_sweep)
    async with _lenient_client() as lenient:
        deleted = await lenient.delete(f"/v1/projects/{pid}")

    assert deleted.status_code == 500
    assert _live(synced_mac, pid) == {}


async def test_project_delete_retries_cleanly_after_the_store_delete_fails(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    synced_mac: SyncAcceptor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A store fault after the tombstones leaves the project, and a retry finishes it."""
    project = await _create(client, tool_overrides={"web_search": True})
    pid = project["id"]
    real_delete = isolated_store.delete_project
    failures = [RuntimeError("the database is busy")]

    def flaky_delete(project_id: str) -> None:
        if failures:
            raise failures.pop()
        real_delete(project_id)

    monkeypatch.setattr(isolated_store, "delete_project", flaky_delete)
    async with _lenient_client() as lenient:
        first = await lenient.delete(f"/v1/projects/{pid}")
    assert first.status_code == 500
    assert isolated_store.get_project(pid) is not None
    assert _live(synced_mac, pid) == {}

    retried = await client.delete(f"/v1/projects/{pid}")

    assert retried.status_code == 204
    assert isolated_store.get_project(pid) is None
    assert _live(synced_mac, pid) == {}


async def test_create_with_overrides_answers_sync_starting_and_creates_nothing(
    client: httpx.AsyncClient, isolated_store: ChatStore, synced_mac: SyncAcceptor
) -> None:
    synced_mac._mac_device_id = None  # The sidecar has not said hello.

    created = await client.post(
        "/v1/projects", json={"name": "N", "tool_overrides": {"web_search": True}}
    )

    assert created.status_code == 503
    assert created.json()["error"]["code"] == "sync_starting"
    assert isolated_store.list_projects().items == []
    assert synced_mac.hub.store.head() == 0


async def test_create_removes_the_project_when_its_toggles_fail_to_publish(
    isolated_store: ChatStore, synced_mac: SyncAcceptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 500 after the create leaves no project behind, so a retry cannot duplicate it."""

    async def broken_publish(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the change log is down")

    monkeypatch.setattr(rest, "replace_project_toggles", broken_publish)
    async with _lenient_client() as lenient:
        created = await lenient.post(
            "/v1/projects", json={"name": "N", "tool_overrides": {"web_search": True}}
        )

    assert created.status_code == 500
    assert isolated_store.list_projects().items == []
