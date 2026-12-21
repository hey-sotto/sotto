# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the liveness and readiness probes.

``GET /health`` is liveness only and must succeed even when the model backend is
down. ``GET /health/ready`` reports backend usability via the injected
``ModelClient.health()``: 200 when reachable, 503 with the OpenAI error envelope
(api.md section 9) when not. Both are exercised with an in-process fake, so the
suite needs no GPU (agent-loop.md section 9).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from orchestrator import __version__
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import FakeModelClient


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def _clear_overrides() -> AsyncIterator[None]:
    """Drop any dependency override this module installed after each test."""
    yield
    app.dependency_overrides.pop(get_model_client, None)


async def test_health_is_liveness_only(client: httpx.AsyncClient) -> None:
    """``/health`` reports ok and version without ever touching the backend.

    Even with an unhealthy backend injected, liveness stays 200: the probe must
    not depend on the model engine being up.
    """
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=False)

    response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body == {"status": "ok", "version": __version__}


async def test_ready_returns_200_when_backend_healthy(client: httpx.AsyncClient) -> None:
    """``/health/ready`` is 200 ready when the injected client's health() is True."""
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=True)

    response = await client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    # The recognizer on loopback is not running in the suite, so the flag is false.
    assert body == {"status": "ready", "stt_available": False}


async def test_ready_returns_503_envelope_when_backend_unhealthy(
    client: httpx.AsyncClient,
) -> None:
    """``/health/ready`` is 503 with the OpenAI error envelope when health() is False."""
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=False)

    response = await client.get("/health/ready")

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["type"] == "upstream_error"
    assert error["code"] == "model_backend_unavailable"
    assert error["param"] is None
    assert isinstance(error["message"], str) and error["message"]
