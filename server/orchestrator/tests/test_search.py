# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the server-side web_search tool (tools.md: a Mac-side tool).

``web_search`` runs inside the orchestrator (executor "server"), so it needs no
phone and no device. It queries a :class:`SearchBackend` port and returns the hits
as a tool result. These exercise the executor against an in-process fake backend:
no network, no SearXNG instance.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from orchestrator.model.types import ToolCall, ToolSpec
from orchestrator.search import (
    SearchBlockedError,
    SearchResult,
    SearxngBackend,
    weather_candidates,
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
                title="sotto", url="https://sotto.doyled-it.com", snippet="private assistant"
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
                    {"title": "sotto", "url": "https://sotto.doyled-it.com", "content": "private"},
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
        title="sotto", url="https://sotto.doyled-it.com", snippet="private"
    )


# --- weather answers, infoboxes, and the deployment config --------------------------

_FIXTURES = Path(__file__).parent / "fixtures"
_REPO = Path(__file__).resolve().parents[3]


def _load_weather(name: str) -> dict[str, Any]:
    """A real SearXNG ``engines=openmeteo`` response, recorded from the pinned image."""
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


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


def _empty_weather() -> dict[str, object]:
    return _general([], unresponsive_engines=[])


def _hits(count: int) -> list[dict[str, str]]:
    return [
        {"title": f"hit {i}", "url": f"https://example.test/{i}", "content": f"body {i}"}
        for i in range(count)
    ]


async def _search(
    handler: Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]],
    query: str,
    max_results: int,
    **options: float,
) -> list[SearchResult]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        return await SearxngBackend("http://searxng.local", client=client, **options).search(
            query, max_results=max_results
        )
    finally:
        await client.aclose()


async def test_weather_answer_leads_results() -> None:
    """A weather query asks the weather engine for the place and leads with its answer."""
    weather = _load_weather("searxng_weather.json")
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        if request.url.params.get("engines") == "openmeteo":
            return httpx.Response(200, json=weather)
        return httpx.Response(200, json=_general(_hits(3)))

    results = await _search(handler, "what's the weather in Lisbon today?", 5)

    weather_calls = [p for p in seen if p.get("engines") == "openmeteo"]
    assert weather_calls == [{"q": "Lisbon", "format": "json", "engines": "openmeteo"}]
    assert results[0].title == "Lisbon: 23 °C, Cloudy"
    assert results[0].url == "https://open-meteo.com"
    snippet = results[0].snippet
    assert snippet.startswith("Feels like 22 °C, wind 6 km/h, humidity 44%, cloud cover 100%.")
    assert "Fri 19:00 22 °C cloudy" in snippet
    assert "Sat 13:00 25 °C fair" in snippet
    assert snippet.endswith("Source: Open-meteo")
    assert [r.title for r in results[1:]] == ["hit 0", "hit 1", "hit 2"]


async def test_forecast_times_are_converted_from_utc_to_the_place() -> None:
    """SearXNG stamps hours in container time (UTC); Tokyo must read as Tokyo time."""
    weather = _load_weather("searxng_weather_tokyo.json")
    # The recorded first hour is 2026-10-30T19:00 UTC, which is Sat 04:00 in Tokyo.
    assert weather["answers"][0]["forecasts"][0]["datetime"]["datetime"] == "2026-10-30T19:00:00"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            return httpx.Response(200, json=weather)
        return httpx.Response(200, json=_general([]))

    results = await _search(handler, "weather in Tokyo tomorrow", 5)

    snippet = results[0].snippet
    assert "Asia/Tokyo" in snippet
    assert "Sat 04:00 13 °C fair" in snippet
    assert "Sat 10:00 20 °C clear sky" in snippet
    assert "Fri 19:00" not in snippet
    # Daily ranges are by Tokyo calendar date, not UTC date.
    assert "Sat 31 Oct 12 to 23 °C" in snippet
    assert "Sun 1 Nov 12 to 20 °C" in snippet


async def test_forecast_spans_the_next_two_days() -> None:
    """Samples every six hours for 48 hours, so tomorrow and tonight are covered."""
    weather = _load_weather("searxng_weather.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            return httpx.Response(200, json=weather)
        return httpx.Response(200, json=_general([]))

    results = await _search(handler, "weather Lisbon", 5)

    snippet = results[0].snippet
    for stamp in ("Fri 19:00", "Sat 01:00", "Sat 07:00", "Sat 13:00", "Sun 07:00", "Sun 13:00"):
        assert stamp in snippet
    assert "Sat 31 Oct 13 to 26 °C" in snippet


async def test_non_weather_query_never_calls_weather_engine() -> None:
    """Only a weather-shaped query spends a second request."""
    engines: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        engines.append(request.url.params.get("engines"))
        return httpx.Response(200, json=_general(_hits(1)))

    await _search(handler, "rust async runtime", 5)
    await _search(handler, "what temperature to bake chicken", 5)
    await _search(handler, "forecast lisbon", 5)

    assert engines == [None, None, None]


async def test_weather_failure_does_not_fail_the_search() -> None:
    """A weather engine fault drops the answer but keeps the ordinary hits."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            return httpx.Response(500)
        return httpx.Response(200, json=_general(_hits(2)))

    results = await _search(handler, "weather Lisbon", 5)

    assert [r.title for r in results] == ["hit 0", "hit 1"]


async def test_weather_retries_with_a_comma_before_the_last_word() -> None:
    """ "Lisbon Portugal" geocodes to nothing; "Lisbon, Portugal" resolves."""
    weather = _load_weather("searxng_weather.json")
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            place = request.url.params["q"]
            asked.append(place)
            return httpx.Response(200, json=weather if "," in place else _empty_weather())
        return httpx.Response(200, json=_general(_hits(1)))

    results = await _search(handler, "current weather Lisbon Portugal", 5)

    assert asked == ["Lisbon Portugal", "Lisbon, Portugal"]
    assert results[0].title == "Lisbon: 23 °C, Cloudy"


async def test_weather_retries_by_dropping_trailing_words() -> None:
    """When no comma form resolves, the leading word alone is tried last."""
    weather = _load_weather("searxng_weather.json")
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            place = request.url.params["q"]
            asked.append(place)
            return httpx.Response(200, json=weather if place == "Lisbon" else _empty_weather())
        return httpx.Response(200, json=_general([]))

    results = await _search(handler, "weather Lisbon downtown", 5)

    assert asked == ["Lisbon downtown", "Lisbon, downtown", "Lisbon"]
    assert results[0].title == "Lisbon: 23 °C, Cloudy"


async def test_weather_retries_are_bounded() -> None:
    """No answer ever costs at most three weather requests."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            asked.append(request.url.params["q"])
            return httpx.Response(200, json=_empty_weather())
        return httpx.Response(200, json=_general(_hits(1)))

    results = await _search(handler, "weather in one two three four", 5)

    assert len(asked) == 3
    assert [r.title for r in results] == ["hit 0"]


async def test_weather_gives_up_at_its_budget_and_search_still_returns() -> None:
    """A weather call slower than its budget is abandoned and the ordinary hits return."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("engines") == "openmeteo":
            await asyncio.sleep(2)
            return httpx.Response(200, json=_load_weather("searxng_weather.json"))
        return httpx.Response(200, json=_general(_hits(2)))

    started = time.monotonic()
    results = await _search(handler, "weather Lisbon", 5, weather_timeout=0.1)

    assert time.monotonic() - started < 1.0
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
        ("What\u2019s the weather in Lisbon today?", "Lisbon"),
        ("weather in Lisbon, Portugal", "Lisbon, Portugal"),
        ("current weather Lisbon Portugal", "Lisbon Portugal"),
        ("weather Lisbon this week", "Lisbon"),
        ("weather in Lisbon on Friday", "Lisbon"),
        ("weather in Lisbon next Friday", "Lisbon"),
        ("what are the weather conditions like in Lisbon this morning", "Lisbon"),
        ("will the weather be good in Lisbon this evening", "Lisbon"),
        ("San Francisco weather tomorrow", "San Francisco"),
        ("forecast for Lisbon", "Lisbon"),
        ("temperature in Tokyo", "Tokyo"),
        ("Tokyo temperature", "Tokyo"),
        ("weather", None),
        ("what is the weather today", None),
        ("weather this weekend", None),
        ("rust async runtime", None),
        ("population of lisbon", None),
        ("what temperature to bake chicken", None),
        ("what temperature should I bake chicken at", None),
        ("forecast lisbon", None),
        ("weather in one two three four five", None),
    ],
)
def test_weather_location(query: str, place: str | None) -> None:
    """The place is what is left of a weather query once the filler is stripped."""
    assert weather_location(query) == place


@pytest.mark.parametrize(
    "query",
    [
        "how's the weather",
        "how\u2019s the weather",
        "weather report",
        "weather outlook",
        "what is the temperature at which water boils",
        "forecast for the quarter",
        "weather balloon how it works",
        "weather widget for my app",
        "which weather app is best",
    ],
)
def test_placeless_weather_queries_reach_no_geocoder(query: str) -> None:
    """Residue that is not a place yields no candidate, so no geocoder request is made."""
    assert weather_candidates(query) == []


@pytest.mark.parametrize(
    ("query", "first"),
    [
        ("weather in college station", "college station"),
        ("weather in cook islands", "cook islands"),
        ("weather in mount cook", "mount cook"),
        ("weather in point pleasant", "point pleasant"),
        ("weather in water valley", "water valley"),
        ("weather french quarter", "french quarter"),
    ],
)
def test_lowercase_places_with_an_everyday_word_still_resolve(query: str, first: str) -> None:
    """Voice transcripts are lowercase; only an all-everyday-word leftover is rejected."""
    assert weather_candidates(query)[0] == first


def test_weather_candidates() -> None:
    """Retries: the place as written, a comma before its last word, then without it."""
    assert weather_candidates("weather in Lisbon") == ["Lisbon"]
    assert weather_candidates("weather in New York") == ["New York", "New, York", "New"]
    assert weather_candidates("weather in Lisbon, Portugal") == [
        "Lisbon, Portugal",
        "Lisbon",
    ]
    assert weather_candidates("rust async") == []


_ENGINES = ["wikipedia", "openmeteo"]


def _yaml(relative: str) -> Any:
    return yaml.safe_load((_REPO / relative).read_text(encoding="utf-8"))


def test_settings_enable_json_and_only_listed_engines() -> None:
    """The instance serves JSON, takes its secret from the env, and runs three engines."""
    settings = _yaml("deploy/searxng/settings.yml")
    assert settings["use_default_settings"]["engines"]["keep_only"] == _ENGINES
    assert settings["search"]["formats"] == ["html", "json"]
    server = settings["server"]
    assert server["secret_key"] == "${SEARXNG_SECRET}"
    assert server["limiter"] is False
    assert server["public_instance"] is False
    assert settings["outgoing"]["request_timeout"] == 3.0
    # An engines override for a name outside keep_only is appended as a new engine.
    # That is how the keyed mojeekapi engine is added; nothing else may be.
    overrides = {e["name"]: e for e in settings["engines"]}
    assert set(overrides) == {"openmeteo", "mojeekapi"}
    # openmeteo ships disabled, so it must be switched on.
    assert overrides["openmeteo"]["disabled"] is False
    assert overrides["openmeteo"]["timeout"] > 3.0
    # The scraped web engines are bot-blocked and must not come back.
    assert not {"duckduckgo", "brave", "mojeek"} & set(
        settings["use_default_settings"]["engines"]["keep_only"]
    )


def test_compose_binds_loopback_only() -> None:
    """The one published port is loopback, the image is pinned, and the secret is not inline."""
    service = _yaml("deploy/searxng/compose.yml")["services"]["searxng"]
    assert service["ports"] == ["127.0.0.1:8888:8080"]
    image = service["image"]
    assert image.startswith("searxng/searxng:")
    tag = image.split(":", 1)[1]
    assert tag != "latest"
    assert re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}-[0-9a-f]{7,}", tag)
    assert service["env_file"] == ["searxng.env"]
    assert "MOJEEK_API_KEY" not in json.dumps(service.get("environment", {}))
    assert (
        "./engines/mojeekapi.py:/usr/local/searxng/searx/engines/mojeekapi.py:ro"
        in service["volumes"]
    )
    assert "SEARXNG_SECRET" not in json.dumps(service.get("environment", {}))
    assert "searxng.env" in (_REPO / ".gitignore").read_text(encoding="utf-8")


def test_compose_runs_unprivileged_in_utc() -> None:
    """Forecast hours are converted from UTC, and the container drops root and caps."""
    service = _yaml("deploy/searxng/compose.yml")["services"]["searxng"]
    assert service["environment"]["TZ"] == "UTC"
    assert service["user"] == "977:977"
    assert service["cap_drop"] == ["ALL"]
    assert "cap_add" not in service
    assert service["security_opt"] == ["no-new-privileges:true"]


async def test_web_search_reports_blocked_engines() -> None:
    """A backend that raises SearchBlockedError resolves to unavailable/search_blocked."""

    class _Blocked:
        async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
            raise SearchBlockedError

    result = await web_search_executor(_Blocked())(_call(query="anything"), _spec())

    assert result.status == "unavailable"
    assert result.error is not None
    assert result.error["code"] == "search_blocked"
    assert "do not retry" in result.error["message"].lower()


async def _searxng(payload: dict[str, Any]) -> list[SearchResult]:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    )
    try:
        return await SearxngBackend("http://searxng.local", client=client).search(
            "sotto", max_results=5
        )
    finally:
        await client.aclose()


async def test_searxng_no_hits_with_unresponsive_engines_is_blocked() -> None:
    """Empty results plus unresponsive engines means the engines were blocked."""
    payload = {"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}
    with pytest.raises(SearchBlockedError):
        await _searxng(payload)


async def test_searxng_unkeyed_mojeek_engine_reads_as_blocked() -> None:
    """A keyless mojeekapi engine is listed unresponsive, so search is unavailable."""
    payload = {
        "results": [],
        "unresponsive_engines": [["mojeekapi", "server API error"]],
    }
    with pytest.raises(SearchBlockedError):
        await _searxng(payload)


async def test_searxng_no_hits_with_answering_engines_is_an_empty_list() -> None:
    """Engines that answered and found nothing stay an ok, empty result."""
    assert await _searxng({"results": [], "unresponsive_engines": []}) == []
    assert await _searxng({"results": []}) == []


async def test_searxng_hits_survive_some_unresponsive_engines() -> None:
    """One blocked engine does not hide the hits the others returned."""
    payload = {
        "results": [{"title": "t", "url": "https://a.example", "content": "c"}],
        "unresponsive_engines": [["brave", "too many requests"]],
    }
    assert len(await _searxng(payload)) == 1


async def test_searxng_hits_survive_an_unkeyed_mojeek_engine() -> None:
    """With no Mojeek key, Wikipedia hits still come back beside the unresponsive engine."""
    payload = {
        "results": [{"title": "t", "url": "https://a.example", "content": "c"}],
        "unresponsive_engines": [["mojeekapi", "server API error"]],
    }
    assert len(await _searxng(payload)) == 1
