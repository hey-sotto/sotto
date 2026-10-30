# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the server-side web_search tool (tools.md: a Mac-side tool).

``web_search`` runs inside the orchestrator (executor "server"), so it needs no
phone and no device. It queries a :class:`SearchBackend` port and returns the hits
as a tool result. These exercise the executor against an in-process fake backend:
no network, no SearXNG instance.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import yaml

from orchestrator.model.types import ToolCall, ToolSpec
from orchestrator.search import (
    SearchResult,
    SearxngBackend,
    weather_location,
    web_search_executor,
)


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


# --- weather answers, infoboxes, and the deployment config --------------------------

_FIXTURES = Path(__file__).parent / "fixtures"
_REPO = Path(__file__).resolve().parents[3]

# The recorded body is the JSON SearXNG's openmeteo engine returns, built to the
# shape webutils.get_json_response and the WeatherAnswer struct produce (see the
# fixture's provenance in deploy/searxng/README.md).
_WEATHER = json.loads((_FIXTURES / "searxng_weather.json").read_text(encoding="utf-8"))


def _general(results: list[dict[str, str]], **extra: object) -> dict[str, object]:
    body: dict[str, object] = {
        "query": "x",
        "results": results,
        "answers": [],
        "corrections": [],
        "infoboxes": [],
        "suggestions": [],
        "unresponsive_engines": [],
    }
    body.update(extra)
    return body


def _hits(count: int) -> list[dict[str, str]]:
    return [
        {"title": f"hit {i}", "url": f"https://example.test/{i}", "content": f"body {i}"}
        for i in range(count)
    ]


async def _search(
    handler: Callable[[httpx.Request], httpx.Response], query: str, max_results: int
) -> list[SearchResult]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        return await SearxngBackend("http://searxng.local", client=client).search(
            query, max_results=max_results
        )
    finally:
        await client.aclose()


async def test_weather_answer_leads_results() -> None:
    """A weather query asks the weather engine for the place and leads with its answer."""
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        if request.url.params.get("engines") == "openmeteo":
            return httpx.Response(200, json=_WEATHER)
        return httpx.Response(200, json=_general(_hits(3)))

    results = await _search(handler, "what's the weather in Lisbon today?", 5)

    weather_calls = [p for p in seen if p.get("engines") == "openmeteo"]
    assert weather_calls == [{"q": "Lisbon", "format": "json", "engines": "openmeteo"}]
    assert results[0].title == "Lisbon: 20 °C, Partly cloudy"
    assert results[0].url == "https://open-meteo.com"
    assert "Feels like 19 °C" in results[0].snippet
    assert "wind 12 km/h" in results[0].snippet
    assert "humidity 66%" in results[0].snippet
    assert "Fri 19:00 19 °C partly cloudy" in results[0].snippet
    assert [r.title for r in results[1:]] == ["hit 0", "hit 1", "hit 2"]


async def test_non_weather_query_never_calls_weather_engine() -> None:
    """Only a weather-shaped query spends a second request."""
    engines: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        engines.append(request.url.params.get("engines"))
        return httpx.Response(200, json=_general(_hits(1)))

    await _search(handler, "rust async runtime", 5)

    assert engines == [None]


async def test_weather_failure_does_not_fail_the_search() -> None:
    """A weather engine fault drops the answer but keeps the ordinary hits."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            return httpx.Response(500)
        return httpx.Response(200, json=_general(_hits(2)))

    results = await _search(handler, "weather Lisbon", 5)

    assert [r.title for r in results] == ["hit 0", "hit 1"]


async def test_results_capped_after_answers() -> None:
    """Answers and infoboxes count against max_results, ahead of ordinary hits."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_general(
                _hits(5),
                answers=[{"answer": "42", "url": "https://calc.test"}],
                infoboxes=[
                    {
                        "infobox": "Lisbon",
                        "id": "https://en.wikipedia.org/wiki/Lisbon",
                        "content": "Capital of Portugal.",
                        "urls": [
                            {"title": "Wikipedia", "url": "https://en.wikipedia.org/wiki/Lisbon"}
                        ],
                    }
                ],
            ),
        )

    results = await _search(handler, "lisbon", 3)

    assert len(results) == 3
    assert results[0] == SearchResult(title="Answer", url="https://calc.test", snippet="42")
    assert results[1] == SearchResult(
        title="Lisbon",
        url="https://en.wikipedia.org/wiki/Lisbon",
        snippet="Capital of Portugal.",
    )
    assert results[2].title == "hit 0"


@pytest.mark.parametrize(
    ("query", "place"),
    [
        ("weather lisbon", "lisbon"),
        ("What's the weather in Lisbon today?", "Lisbon"),
        ("weather in Lisbon, Portugal", "Lisbon, Portugal"),
        ("San Francisco forecast tomorrow", "San Francisco"),
        ("how hot is it in New York right now, temperature", "New York"),
        ("weather", None),
        ("what is the weather today", None),
        ("rust async runtime", None),
        ("population of lisbon", None),
    ],
)
def test_weather_location(query: str, place: str | None) -> None:
    """The place is what is left of a weather query once the filler is stripped."""
    assert weather_location(query) == place


_SETTINGS = yaml.safe_load((_REPO / "deploy/searxng/settings.yml").read_text(encoding="utf-8"))
_COMPOSE = yaml.safe_load((_REPO / "deploy/searxng/compose.yml").read_text(encoding="utf-8"))
_ENGINES = ["duckduckgo", "brave", "mojeek", "wikipedia", "openmeteo"]


def test_settings_enable_json_and_only_listed_engines() -> None:
    """The instance serves JSON, takes its secret from the env, and runs five engines."""
    assert _SETTINGS["use_default_settings"]["engines"]["keep_only"] == _ENGINES
    assert _SETTINGS["search"]["formats"] == ["html", "json"]
    server = _SETTINGS["server"]
    assert server["secret_key"] == "${SEARXNG_SECRET}"
    assert server["limiter"] is False
    assert server["public_instance"] is False
    assert _SETTINGS["outgoing"]["request_timeout"] == 3.0
    # An engines override for a name outside keep_only would be appended as a new
    # engine, so every override must name a kept one.
    overrides = {e["name"]: e for e in _SETTINGS["engines"]}
    assert set(overrides) <= set(_ENGINES)
    # openmeteo ships disabled and mojeek ships inactive; both must be switched on.
    assert overrides["openmeteo"]["disabled"] is False
    assert overrides["mojeek"]["inactive"] is False


def test_compose_binds_loopback_only() -> None:
    """The one published port is loopback, the image is pinned, and the secret is not inline."""
    service = _COMPOSE["services"]["searxng"]
    assert service["ports"] == ["127.0.0.1:8888:8080"]
    image = service["image"]
    assert image.startswith("searxng/searxng:")
    tag = image.split(":", 1)[1]
    assert tag != "latest"
    assert re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}-[0-9a-f]{7,}", tag)
    assert service["env_file"] == ["searxng.env"]
    assert "SEARXNG_SECRET" not in json.dumps(service.get("environment", {}))
    assert "searxng.env" in (_REPO / ".gitignore").read_text(encoding="utf-8")
