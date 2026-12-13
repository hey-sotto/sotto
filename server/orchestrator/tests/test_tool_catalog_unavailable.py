# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the catalog's ``unavailable_reason`` field (tools.md section 4.5)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from orchestrator.main import app
from orchestrator.tools import NO_SEARCH_BACKEND, TOOL_REGISTRY, unavailable_reason


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_catalog_flags_web_search_without_backend(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SOTTO_SEARXNG_URL", raising=False)
    tools = (await client.get("/v1/tools")).json()["tools"]
    reasons = {t["name"]: t["unavailable_reason"] for t in tools}
    assert reasons["web_search"] == "no_search_backend"
    assert all(v is None for name, v in reasons.items() if name != "web_search")


async def test_catalog_has_no_reasons_with_backend(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOTTO_SEARXNG_URL", "http://searx.test")
    tools = (await client.get("/v1/tools")).json()["tools"]
    assert tools
    assert all("unavailable_reason" in t and t["unavailable_reason"] is None for t in tools)


def test_unavailable_reason_matches_is_withheld() -> None:
    by_name = {d.name: d for d in TOOL_REGISTRY}
    search = by_name["web_search"]
    assert unavailable_reason(search, web_search_configured=False) == NO_SEARCH_BACKEND
    assert unavailable_reason(search, web_search_configured=True) is None
    other = next(d for d in TOOL_REGISTRY if d.name != "web_search")
    assert unavailable_reason(other, web_search_configured=False) is None
