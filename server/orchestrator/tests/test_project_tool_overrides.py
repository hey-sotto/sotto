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
