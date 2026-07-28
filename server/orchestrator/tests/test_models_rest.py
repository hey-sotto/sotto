# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the model-management REST surface (issue #226).

These exercise ``GET /v1/models``, ``POST /v1/models/active``, and
``POST /v1/models/pull`` against a fake :class:`ModelManagementClient` and a real
file-backed :class:`~orchestrator.model_prefs.ModelPrefs` on a temp path, so no
live Ollama or GPU is needed. They cover the listing shape, the pin-then-persist
ordering, the auto-restore, persistence across a router rebuild, the streamed
pull, and the error envelope for a bad tag.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator.main import app
from orchestrator.model.backends.ollama import ModelBackendError
from orchestrator.model_prefs import ModelPrefs
from orchestrator.models_rest import get_model_management_client


class FakeManagementClient:
    """A scripted ModelManagementClient that records pin/pull calls."""

    def __init__(self) -> None:
        self.installed: list[dict[str, Any]] = [
            {"name": "gemma4:26b", "size": 17, "modified_at": "2026-01-01T00:00:00Z"},
            {"name": "gemma4:31b", "size": 21, "modified_at": "2026-02-02T00:00:00Z"},
        ]
        self.loaded: list[dict[str, Any]] = [
            {"name": "gemma4:26b", "size_vram": 99, "expires_at": "2026-12-31T00:00:00Z"}
        ]
        self.pinned: list[str] = []
        self.pin_error: ModelBackendError | None = None
        self.pull_events: list[dict[str, Any]] = [
            {"status": "pulling manifest"},
            {"status": "downloading", "total": 100, "completed": 100},
            {"status": "success"},
        ]

    async def list_models(self) -> list[dict[str, Any]]:
        return self.installed

    async def loaded_models(self) -> list[dict[str, Any]]:
        return self.loaded

    async def pin(self, model: str) -> None:
        if self.pin_error is not None:
            raise self.pin_error
        self.pinned.append(model)

    async def pull(self, model: str) -> AsyncIterator[dict[str, Any]]:
        for event in self.pull_events:
            yield event


@pytest.fixture
def fake_client() -> Iterator[FakeManagementClient]:
    """Install a fake management client via dependency override."""
    fake = FakeManagementClient()
    app.dependency_overrides[get_model_management_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_model_management_client, None)


@pytest.fixture
def prefs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModelPrefs:
    """Swap the process model prefs for a fresh file-backed one per test."""
    fresh = ModelPrefs(tmp_path / "prefs.json")
    monkeypatch.setattr("orchestrator.main.model_prefs", fresh)
    return fresh


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_list_models_returns_sotto_shape(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """GET /v1/models returns installed models, the active tag, and the loaded set."""
    prefs.set_active("gemma4:31b")
    response = await http.get("/v1/models")
    assert response.status_code == 200
    body = response.json()
    assert [m["name"] for m in body["models"]] == ["gemma4:26b", "gemma4:31b"]
    assert body["active"] == "gemma4:31b"
    assert body["loaded"][0]["name"] == "gemma4:26b"


async def test_list_models_active_null_by_default(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """With nothing pinned, active is null (tier routing is on)."""
    body = (await http.get("/v1/models")).json()
    assert body["active"] is None


async def test_set_active_pins_then_persists(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """POST /v1/models/active pins the model and persists it as the active choice."""
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    assert response.status_code == 200
    assert response.json()["active"] == "gemma4:31b"
    assert fake_client.pinned == ["gemma4:31b"]
    assert prefs.get_active() == "gemma4:31b"


async def test_set_active_null_restores_routing_without_pinning(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Posting null clears the active model and never touches the backend."""
    prefs.set_active("gemma4:31b")
    response = await http.post("/v1/models/active", json={"model": None})
    assert response.status_code == 200
    assert response.json()["active"] is None
    assert prefs.get_active() is None
    assert fake_client.pinned == []


async def test_set_active_applies_to_the_request_router(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """After a switch, the per-request router resolves every tier to the active tag."""
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    from orchestrator.main import request_router

    router = request_router()
    assert router.resolve("fast") == "gemma4:31b"
    assert router.resolve("quality") == "gemma4:31b"


async def test_set_active_bad_tag_is_404_and_does_not_persist(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """An unknown tag returns 404 model_not_found and leaves no active persisted."""
    fake_client.pin_error = ModelBackendError("model 'nope' not found", status_code=404)
    response = await http.post("/v1/models/active", json={"model": "nope"})
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "model_not_found"
    assert prefs.get_active() is None


async def test_list_models_backend_down_is_502(http: httpx.AsyncClient, prefs: ModelPrefs) -> None:
    """An unreachable backend surfaces 502 model_backend_unavailable."""

    class DownClient(FakeManagementClient):
        async def list_models(self) -> list[dict[str, Any]]:
            raise ModelBackendError("cannot reach the model backend")

    app.dependency_overrides[get_model_management_client] = lambda: DownClient()
    try:
        response = await http.get("/v1/models")
    finally:
        app.dependency_overrides.pop(get_model_management_client, None)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "model_backend_unavailable"


async def test_pull_streams_ndjson_progress(
    http: httpx.AsyncClient, fake_client: FakeManagementClient
) -> None:
    """POST /v1/models/pull streams one JSON progress object per line."""
    response = await http.post("/v1/models/pull", json={"model": "gemma4:26b"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert lines[0] == {"status": "pulling manifest"}
    assert lines[-1] == {"status": "success"}


async def test_pull_rejects_empty_model(
    http: httpx.AsyncClient, fake_client: FakeManagementClient
) -> None:
    """An empty model tag fails schema validation with the OpenAI envelope."""
    response = await http.post("/v1/models/pull", json={"model": ""})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "schema_validation"
