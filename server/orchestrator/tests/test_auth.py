# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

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


async def test_missing_peer_header_is_rejected_when_required(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the escape hatch off, a request lacking X-Sotto-Peer is rejected (403).

    audio.md sections 2.1 and 9 make the sidecar-stamped X-Sotto-Peer header mandatory
    as defense in depth: only the sidecar should reach the loopback surface. This is
    distinct from the no-token Authorization posture above; it fails closed so a local
    process cannot bypass the iroh trust boundary and hit the full API.
    """
    monkeypatch.delenv("SOTTO_ALLOW_MISSING_PEER", raising=False)

    resp = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 403
    error = resp.json()["error"]
    assert error["code"] == "peer_header_required"


async def test_present_peer_header_passes_when_required(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request that carries a non-empty X-Sotto-Peer is admitted even with the check on."""
    monkeypatch.delenv("SOTTO_ALLOW_MISSING_PEER", raising=False)

    resp = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Peer": "z-base-32-endpoint-id"},
    )
    assert resp.status_code == 200


async def test_blank_peer_header_is_rejected_when_required(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A present-but-empty X-Sotto-Peer is treated as absent and rejected (403)."""
    monkeypatch.delenv("SOTTO_ALLOW_MISSING_PEER", raising=False)

    resp = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Peer": "   "},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "peer_header_required"


@pytest.mark.parametrize("path", ["/health", "/health/ready"])
async def test_health_probes_are_exempt_from_peer_header(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Health and readiness probes never require X-Sotto-Peer, even with the check on.

    The container healthcheck and the compose bring-up hit these paths without a
    sidecar-stamped header, so the peer backstop must not fail them closed.
    """
    monkeypatch.delenv("SOTTO_ALLOW_MISSING_PEER", raising=False)

    resp = await client.get(path)
    assert resp.status_code not in (401, 403)
