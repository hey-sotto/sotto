# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the server-side web_search tool (tools.md: a Mac-side tool).

``web_search`` runs inside the orchestrator (executor "server"), so it needs no
phone and no device. It queries a :class:`SearchBackend` port and returns the hits
as a tool result. These exercise the executor against an in-process fake backend:
no network, no SearXNG instance.
"""

from __future__ import annotations

import httpx

from orchestrator.model.types import ToolCall, ToolSpec
from orchestrator.search import SearchResult, SearxngBackend, web_search_executor


def _spec() -> ToolSpec:
    return ToolSpec(
        name="web_search", description="d", parameters={}, executor="server", risk="low"
    )


def _call(**arguments: object) -> ToolCall:
    return ToolCall(id="c1", name="web_search", arguments=dict(arguments))


class _FakeBackend:
    def __init__(self, results: list[SearchResult] | None = None, *, fail: bool = False) -> None:
        self._results = results or []
        self._fail = fail
        self.seen: list[tuple[str, int]] = []

    async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
        if self._fail:
            raise RuntimeError("backend down")
        self.seen.append((query, max_results))
        return self._results


async def test_web_search_returns_results() -> None:
    """A query returns the backend's hits as an ok tool result."""
    backend = _FakeBackend(
        [
            SearchResult(
                title="SOTTO", url="https://sotto.doyled-it.com", snippet="private assistant"
            )
        ]
    )
    executor = web_search_executor(backend)
    result = await executor(_call(query="sotto", max_results=3), _spec())

    assert result.status == "ok"
    assert result.output is not None
    hits = result.output["results"]
    assert hits[0]["url"] == "https://sotto.doyled-it.com"
    assert backend.seen == [("sotto", 3)]


async def test_web_search_rejects_a_missing_query() -> None:
    """A call with no query is a client error, never dispatched to the backend."""
    backend = _FakeBackend()
    executor = web_search_executor(backend)
    result = await executor(_call(), _spec())

    assert result.status == "error"
    assert result.error is not None
    assert backend.seen == []


async def test_web_search_degrades_when_the_backend_fails() -> None:
    """A backend failure resolves to unavailable, not a raised exception."""
    backend = _FakeBackend(fail=True)
    executor = web_search_executor(backend)
    result = await executor(_call(query="anything"), _spec())

    assert result.status == "unavailable"
    assert result.error is not None


async def test_searxng_backend_maps_json_results() -> None:
    """SearxngBackend queries the JSON endpoint and maps hits onto SearchResult."""
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["q"] = request.url.params.get("q", "")
        seen["format"] = request.url.params.get("format", "")
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "SOTTO", "url": "https://sotto.doyled-it.com", "content": "private"},
                    {"title": "iroh", "url": "https://iroh.computer", "content": "p2p"},
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    backend = SearxngBackend("http://searxng.local/", client=client)
    try:
        results = await backend.search("sotto", max_results=1)
    finally:
        await client.aclose()

    assert seen == {"q": "sotto", "format": "json"}
    # max_results clamps the mapped hits.
    assert len(results) == 1
    assert results[0] == SearchResult(
        title="SOTTO", url="https://sotto.doyled-it.com", snippet="private"
    )
