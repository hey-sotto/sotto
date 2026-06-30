"""Tests for the no-token authentication posture (api.md section 3.1).

App-layer auth is the iroh peer public key, enforced at the sidecar against the
trust store before any HTTP byte reaches the orchestrator (transport.md section
5.2). The HTTP layer therefore requires no ``Authorization`` header, validates
none, and must never return 401/403 for a missing or bogus one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from orchestrator.main import app, get_model_client
from orchestrator.model.testing import EchoModelClient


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
def echo_backend() -> AsyncIterator[None]:
    """Override the model client with an in-process echo client for every test."""
    app.dependency_overrides[get_model_client] = EchoModelClient
    yield
    app.dependency_overrides.pop(get_model_client, None)


# No header, then a deliberately bogus one. The server must ignore the value
# entirely; neither absence nor garbage may produce a 401/403.
_AUTH_HEADERS = [None, {"Authorization": "Bearer wrong"}]


@pytest.mark.parametrize("headers", _AUTH_HEADERS)
async def test_health_ignores_authorization(
    client: httpx.AsyncClient, headers: dict[str, str] | None
) -> None:
    """``/health`` succeeds with no header and with a bogus one, never 401/403."""
    response = await client.get("/health", headers=headers)

    assert response.status_code == 200
    assert response.status_code not in (401, 403)


@pytest.mark.parametrize("headers", _AUTH_HEADERS)
async def test_chat_completions_ignores_authorization(
    client: httpx.AsyncClient, headers: dict[str, str] | None
) -> None:
    """``/v1/chat/completions`` succeeds regardless of the Authorization header."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.status_code not in (401, 403)


@pytest.mark.parametrize("headers", _AUTH_HEADERS)
async def test_no_endpoint_returns_401_or_403(
    client: httpx.AsyncClient, headers: dict[str, str] | None
) -> None:
    """Even an unknown path returns 404, never an auth challenge (401/403)."""
    ready = await client.get("/health/ready", headers=headers)
    assert ready.status_code not in (401, 403)

    unknown = await client.get("/does-not-exist", headers=headers)
    assert unknown.status_code == 404
    assert unknown.status_code not in (401, 403)
