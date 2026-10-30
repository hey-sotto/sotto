# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The server-side web_search tool (tools.md: a Mac-side tool).

``web_search`` has executor "server", so it runs inside the orchestrator and needs
no phone: the model asks, the orchestrator queries a :class:`SearchBackend`, and the
hits go straight back into the model. The executor is decoupled from any provider
through the port so the default adapter can be a self-hosted SearXNG (matching
SOTTO's no-third-party posture: point it at a SearXNG instance you run) while tests
use an in-process fake.

Every failure resolves to a terminal :class:`ToolResult` rather than raising: a
missing query is a client ``error``, and a backend fault is ``unavailable``, so a
search that cannot run never fails the whole turn.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from orchestrator.model.types import ToolCall, ToolResult, ToolSpec
from orchestrator.tool_dispatch import ServerToolFn

logger = logging.getLogger(__name__)

_DEFAULT_MAX_RESULTS = 5
_MAX_RESULTS_CAP = 10

_WEATHER_ENGINE = "openmeteo"
_WEATHER_URL = "https://open-meteo.com"
_WEATHER_TRIGGERS = frozenset({"weather", "forecast", "temperature"})
# Words that frame a weather question without naming a place. What is left once they
# are gone is handed to the weather engine's geocoder, which only resolves a bare
# place name ("Lisbon", "Lisbon, Portugal"), never a sentence.
_WEATHER_FILLER = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "at",
        "be",
        "better",
        "can",
        "cold",
        "current",
        "currently",
        "do",
        "does",
        "for",
        "going",
        "hot",
        "how",
        "i",
        "in",
        "is",
        "it",
        "it's",
        "its",
        "like",
        "me",
        "my",
        "near",
        "need",
        "now",
        "of",
        "outside",
        "please",
        "right",
        "show",
        "should",
        "tell",
        "the",
        "there",
        "this",
        "to",
        "today",
        "today's",
        "tomorrow",
        "tonight",
        "warm",
        "weekend",
        "what",
        "what's",
        "whats",
        "will",
    }
)
_FORECAST_STEP = 3
_FORECAST_ENTRIES = 3


@dataclass(slots=True)
class SearchResult:
    """One web search hit.

    Arguments:
        title: The result title.
        url: The result URL.
        snippet: A short extract shown under the title.
    """

    title: str
    url: str
    snippet: str


class SearchBackend(Protocol):
    """The port a web search provider implements."""

    async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
        """Return up to ``max_results`` hits for ``query``.

        Arguments:
            query: The already-validated, non-empty search string.
            max_results: The clamped maximum number of hits to return.

        Returns:
            The hits, most relevant first.
        """
        ...


def web_search_executor(backend: SearchBackend) -> ServerToolFn:
    """Build the in-process executor for the ``web_search`` tool over ``backend``.

    Arguments:
        backend: The search provider the executor queries.

    Returns:
        A :data:`~orchestrator.tool_dispatch.ServerToolFn` the dispatcher registers
        under the name ``web_search``.
    """

    async def _execute(call: ToolCall, spec: ToolSpec) -> ToolResult:
        query = call.arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return ToolResult(
                status="error",
                error={
                    "code": "invalid_arguments",
                    "message": "web_search requires a non-empty 'query'",
                },
            )
        raw_max = call.arguments.get("max_results", _DEFAULT_MAX_RESULTS)
        max_results = _DEFAULT_MAX_RESULTS
        if isinstance(raw_max, int) and not isinstance(raw_max, bool):
            max_results = max(1, min(raw_max, _MAX_RESULTS_CAP))
        try:
            results = await backend.search(query.strip(), max_results=max_results)
        except Exception:
            logger.warning("web_search: backend query failed", exc_info=True)
            return ToolResult(
                status="unavailable",
                error={
                    "code": "search_unavailable",
                    "message": "the search backend is unavailable",
                },
            )
        return ToolResult(
            status="ok",
            output={
                "results": [{"title": r.title, "url": r.url, "snippet": r.snippet} for r in results]
            },
        )

    return _execute


def weather_location(query: str) -> str | None:
    """Pull the place out of a weather question, or None when it is not one.

    SearXNG's weather engine geocodes the whole query string, and the geocoder
    resolves only a bare place name, so ``weather in Lisbon today`` finds nothing
    while ``Lisbon`` does. A query counts as a weather question when it contains
    ``weather``, ``forecast`` or ``temperature``; the place is whatever remains after
    those words and the usual framing words are dropped.

    Arguments:
        query: The user's search string.

    Returns:
        The place text (original casing, commas kept) or None when the query is not
        about weather or names no place.
    """
    tokens = query.replace("?", " ").split()
    keys = [token.lower().strip(".,!;:") for token in tokens]
    if not _WEATHER_TRIGGERS.intersection(keys):
        return None
    kept = [
        token
        for token, key in zip(tokens, keys, strict=True)
        if key and key not in _WEATHER_TRIGGERS and key not in _WEATHER_FILLER
    ]
    place = " ".join(kept).strip(" ,.!;:")
    return place or None


def _number(measure: object) -> str | None:
    """Render a ``{"val": 12.3, "unit": "km/h"}`` measure as ``12 km/h``."""
    if not isinstance(measure, dict) or not isinstance(measure.get("val"), (int, float)):
        return None
    unit = measure.get("unit")
    text = f"{round(measure['val'])}"
    return f"{text} {unit}" if isinstance(unit, str) and unit else text


def _weather_snippet(answer: dict[str, Any]) -> str:
    """Condense a SearXNG ``WeatherAnswer`` into the lines the model needs."""
    current = answer.get("current") or {}
    parts: list[str] = []
    if (feels := _number(current.get("feels_like"))) is not None:
        parts.append(f"Feels like {feels}")
    if (wind := _number(current.get("wind_speed"))) is not None:
        parts.append(f"wind {wind}")
    humidity = current.get("humidity")
    if isinstance(humidity, dict) and isinstance(humidity.get("val"), (int, float)):
        parts.append(f"humidity {round(humidity['val'])}%")
    cloud = current.get("cloud_cover")
    if isinstance(cloud, (int, float)):
        parts.append(f"cloud cover {round(cloud)}%")
    text = ", ".join(parts)
    forecasts = answer.get("forecasts") or []
    steps: list[str] = []
    for entry in forecasts[::_FORECAST_STEP][:_FORECAST_ENTRIES]:
        temperature = _number(entry.get("temperature"))
        when = _forecast_time((entry.get("datetime") or {}).get("datetime"))
        condition = entry.get("condition")
        if temperature is None or when is None or not isinstance(condition, str):
            continue
        steps.append(f"{when} {temperature} {condition}")
    if steps:
        text = f"{text}. Next: {'; '.join(steps)}" if text else f"Next: {'; '.join(steps)}"
    service = answer.get("service")
    if isinstance(service, str) and service:
        text = f"{text}. Source: {service}" if text else f"Source: {service}"
    return text


def _forecast_time(stamp: object) -> str | None:
    """Format a forecast's ISO timestamp as ``Fri 19:00`` (local time at the place)."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp).strftime("%a %H:%M")
    except ValueError:
        return None


def _answer_result(answer: dict[str, Any]) -> SearchResult | None:
    """Map one SearXNG ``answers`` entry (a weather answer or a plain one)."""
    if isinstance(answer.get("current"), dict):
        current = answer["current"]
        title = current.get("summary")
        if not isinstance(title, str) or not title:
            return None
        return SearchResult(
            title=title,
            url=answer.get("url") or _WEATHER_URL,
            snippet=_weather_snippet(answer),
        )
    text = answer.get("answer")
    if not isinstance(text, str) or not text:
        return None
    return SearchResult(title="Answer", url=answer.get("url") or "", snippet=text)


def _infobox_result(box: dict[str, Any]) -> SearchResult | None:
    """Map one SearXNG ``infoboxes`` entry (for example a Wikipedia summary)."""
    title = box.get("infobox")
    if not isinstance(title, str) or not title:
        return None
    url = ""
    urls = box.get("urls")
    if isinstance(urls, list) and urls and isinstance(urls[0], dict):
        url = urls[0].get("url") or ""
    url = url or box.get("id") or ""
    return SearchResult(title=title, url=url, snippet=box.get("content") or "")


class SearxngBackend:
    """A :class:`SearchBackend` backed by a self-hosted SearXNG JSON endpoint.

    SearXNG is a self-hostable metasearch engine, so pointing web_search at your own
    instance keeps searches off any third party's logs, consistent with SOTTO's
    posture. It queries ``GET {base_url}/search?q=...&format=json`` and maps the JSON
    onto :class:`SearchResult`, in this order: ``answers`` and ``infoboxes`` first
    (the instant answer a question deserves), then the ordinary ``results``.

    A weather question (see :func:`weather_location`) also asks the ``openmeteo``
    engine for the place by name, because that engine is outside the general
    category and only understands a bare place. The extra call is best effort: if it
    fails, the ordinary hits still come back.

    Arguments:
        base_url: The SearXNG instance base URL.
        client: An httpx client to reuse, or None to open a short-lived one per query.
        timeout: The per-query timeout in seconds when opening an own client.
    """

    def __init__(
        self, base_url: str, *, client: httpx.AsyncClient | None = None, timeout: float = 5.0
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._timeout = timeout

    async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
        """Query SearXNG and return up to ``max_results`` mapped hits.

        Arguments:
            query: The validated, non-empty search string.
            max_results: The clamped maximum number of hits to return.

        Returns:
            Answers and infoboxes first, then the ordinary hits, capped at
            ``max_results``.
        """
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            place = weather_location(query)
            general, weather = await asyncio.gather(
                self._get(client, {"q": query, "format": "json"}),
                self._weather(client, place) if place else _none(),
                return_exceptions=True,
            )
        finally:
            if self._client is None:
                await client.aclose()
        if isinstance(general, BaseException):
            raise general
        leading: list[SearchResult] = []
        for payload in (weather, general):
            if not isinstance(payload, dict):
                continue
            for answer in payload.get("answers") or []:
                if isinstance(answer, dict) and (hit := _answer_result(answer)):
                    leading.append(hit)
            for box in payload.get("infoboxes") or []:
                if isinstance(box, dict) and (hit := _infobox_result(box)):
                    leading.append(hit)
        hits = [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
            )
            for item in (general.get("results") or [])
        ]
        return (leading + hits)[:max_results]

    async def _get(self, client: httpx.AsyncClient, params: dict[str, str]) -> dict[str, Any]:
        response = await client.get(f"{self._base_url}/search", params=params)
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    async def _weather(self, client: httpx.AsyncClient, place: str) -> dict[str, Any] | None:
        """Ask only the weather engine about ``place``; a fault yields None."""
        try:
            return await self._get(
                client, {"q": place, "format": "json", "engines": _WEATHER_ENGINE}
            )
        except Exception:
            logger.warning("web_search: weather lookup failed", exc_info=True)
            return None


async def _none() -> None:
    return None
