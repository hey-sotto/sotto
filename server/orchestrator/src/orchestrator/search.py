# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The server-side web_search tool (tools.md: a Mac-side tool).

``web_search`` has executor "server", so it runs inside the orchestrator and needs
no phone: the model asks, the orchestrator queries a :class:`SearchBackend`, and the
hits go straight back into the model. The executor is decoupled from any provider
through the port so the default adapter can be a self-hosted SearXNG (matching
sotto's no-third-party posture: point it at a SearXNG instance you run) while tests
use an in-process fake.

Every failure resolves to a terminal :class:`ToolResult` rather than raising: a
missing query is a client ``error``, and a backend fault is ``unavailable``, so a
search that cannot run never fails the whole turn.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from orchestrator.model.types import ToolCall, ToolResult, ToolSpec
from orchestrator.tool_dispatch import ServerToolFn

logger = logging.getLogger(__name__)

_DEFAULT_MAX_RESULTS = 5
_MAX_RESULTS_CAP = 10

_WEATHER_ENGINE = "openmeteo"
_WEATHER_URL = "https://open-meteo.com"
_WEATHER_TRIGGERS = frozenset({"weather", "forecast", "forecasts", "temperature", "temperatures"})
_PLACE_PREPOSITIONS = frozenset({"in", "at", "for", "near"})
_MAX_PLACE_WORDS = 4
_WEATHER_ATTEMPTS = 3
_WEATHER_BUDGET_S = 4.0
# Words that frame a weather question without naming a place. What is left once they
# are gone is handed to the weather engine's geocoder, which only resolves a bare
# place name ("Lisbon", "Lisbon, Portugal"), never a sentence.
_FILLER_WORDS = (
    "a about afternoon all an and any are at be better can coming cold condition conditions "
    "current currently day days degrees do does during evening for friday go going good got "
    "hot how i in is it it's its later like look looking me midday monday morning my near need "
    "next night noon now of on outside over please raining rainy right saturday show should "
    "sunday tell thursday the there this to today today's tomorrow tonight tuesday warm "
    "wednesday week weekday weekdays weekend wearing what what's whats will with "
    "how's where's when's who whom whose when where why which that these those outlook "
    "report reports update updates info information summary"
)
_WEATHER_FILLER = frozenset(_FILLER_WORDS.split())
# Everyday words that show up beside "weather", "forecast" or "temperature" in questions
# that are not about a place. A lowercase leftover made up only of these is not sent to
# the geocoder ("water boils"); one with any other word is ("college station"), since
# voice transcripts are lowercase. A capitalised word is taken as a place regardless.
_NOT_PLACE_TEXT = (
    "api app apps balloon bake baking best boil boils boiling bread cake chicken cook "
    "cooking data dew freeze freezes freezing function map maps melt melts model "
    "models oven point quarter radar sensor service station stations water widget works"
)
_NOT_PLACE_WORDS = frozenset(_NOT_PLACE_TEXT.split())

# Forecast sampling: SearXNG returns hourly entries from now for about three days.
_FORECAST_STEP_HOURS = 6
_FORECAST_SAMPLES = 8
_DAILY_RANGES = 3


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


class SearchBlockedError(Exception):
    """The search found nothing because its engines were not answering.

    Raised by a backend when no hit came back and the provider reported engines that
    did not respond (blocked, rate limited, CAPTCHA). It is not raised when the
    engines answered and simply found nothing.
    """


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
        except SearchBlockedError:
            logger.warning("web_search: search engines are not answering")
            return ToolResult(
                status="unavailable",
                error={
                    "code": "search_blocked",
                    "message": (
                        "the search engines are not answering right now. Do not retry or "
                        "reword the search; tell the user web search is unavailable."
                    ),
                },
            )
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


def _place_tokens(query: str) -> list[str]:
    """Tokens of a weather question that name a place, or [] when it is not one."""
    tokens = query.replace("\u2019", "'").replace("\u2018", "'").replace("?", " ").split()
    keys = [token.lower().strip(".,!;:") for token in tokens]
    if not _WEATHER_TRIGGERS.intersection(keys):
        return []
    residue = [
        (index, token)
        for index, (token, key) in enumerate(zip(tokens, keys, strict=True))
        if key and key not in _WEATHER_TRIGGERS and key not in _WEATHER_FILLER
    ]
    if not residue or len(residue) > _MAX_PLACE_WORDS:
        return []
    capitalised = any(token[:1].isupper() for _, token in residue)
    if not capitalised and all(
        token.lower().strip(".,!;:") in _NOT_PLACE_WORDS for _, token in residue
    ):
        return []
    if "weather" not in keys:
        # "forecast" and "temperature" also turn up in cooking and science questions,
        # so they need a place-like token: a preposition followed by the place, or a
        # capitalised word ("temperature in Tokyo", "Tokyo temperature").
        first_residue = residue[0][0]
        after_preposition = any(
            key in _PLACE_PREPOSITIONS and index < residue[-1][0]
            for index, key in enumerate(keys)
            if index < first_residue
        )
        if not (after_preposition or capitalised):
            return []
    return [token for _, token in residue]


def weather_candidates(query: str) -> list[str]:
    """The place names to try for a weather question, best first, at most three.

    The geocoder is exact about its input, so the place as written comes first, then
    the same with a comma before its last word (``Lisbon Portugal`` becomes
    ``Lisbon, Portugal``, the form it accepts), then without the last word.

    Arguments:
        query: The user's search string.

    Returns:
        Candidate place strings (original casing), or an empty list when the query is
        not a weather question or names no place.
    """
    tokens = _place_tokens(query)
    if not tokens:
        return []
    clean = [token.strip(" ,.!;:") for token in tokens]
    candidates = [" ".join(tokens).strip(" ,.!;:")]
    if len(clean) > 1:
        if "," not in tokens[-2]:
            candidates.append(f"{' '.join(clean[:-1])}, {clean[-1]}")
        candidates.append(" ".join(clean[:-1]))
    unique: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in unique:
            unique.append(candidate)
    return unique[:_WEATHER_ATTEMPTS]


def weather_location(query: str) -> str | None:
    """Pull the place out of a weather question, or None when it is not one.

    SearXNG's weather engine geocodes the whole query string, and the geocoder
    resolves only a bare place name, so ``weather in Lisbon today`` finds nothing
    while ``Lisbon`` does. ``weather`` marks a weather question; ``forecast`` and
    ``temperature`` do only alongside a place-like word. The place is whatever remains
    after those words and the usual framing words are dropped, and a leftover of more
    than four words is not treated as a place.

    Arguments:
        query: The user's search string.

    Returns:
        The place text (original casing, commas kept) or None.
    """
    candidates = weather_candidates(query)
    return candidates[0] if candidates else None


def _number(measure: object) -> str | None:
    """Render a ``{"val": 12.3, "unit": "km/h"}`` measure as ``12 km/h``."""
    if not isinstance(measure, dict) or not isinstance(measure.get("val"), (int, float)):
        return None
    unit = measure.get("unit")
    text = f"{round(measure['val'])}"
    return f"{text} {unit}" if isinstance(unit, str) and unit else text


def _local_time(stamp: object, zone: ZoneInfo | None) -> datetime | None:
    """Parse a forecast stamp (naive UTC, see compose.yml) into the place's time."""
    if not isinstance(stamp, str):
        return None
    try:
        moment = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
    except ValueError:
        return None
    return moment.astimezone(zone) if zone else moment


def _zone(name: object) -> ZoneInfo | None:
    if not isinstance(name, str) or not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _forecast_lines(answer: dict[str, Any], zone: ZoneInfo | None) -> list[str]:
    """Sampled hours and per-day ranges from a weather answer's forecasts."""
    entries: list[tuple[datetime, dict[str, Any]]] = []
    for entry in answer.get("forecasts") or []:
        if not isinstance(entry, dict):
            continue
        when = _local_time((entry.get("datetime") or {}).get("datetime"), zone)
        if when is not None:
            entries.append((when, entry))
    lines: list[str] = []
    samples: list[str] = []
    for when, entry in entries[::_FORECAST_STEP_HOURS][:_FORECAST_SAMPLES]:
        temperature = _number(entry.get("temperature"))
        condition = entry.get("condition")
        if temperature is not None and isinstance(condition, str):
            samples.append(f"{when:%a %H:%M} {temperature} {condition}")
    if samples:
        label = zone.key if zone else "UTC"
        lines.append(f"Next 48 hours (local time, {label}): {'; '.join(samples)}")
    days: dict[Any, list[float]] = {}
    unit = ""
    for when, entry in entries:
        measure = entry.get("temperature")
        if isinstance(measure, dict) and isinstance(measure.get("val"), (int, float)):
            days.setdefault(when.date(), []).append(measure["val"])
            unit = unit or str(measure.get("unit") or "")
    ranges = [
        f"{day:%a} {day.day} {day:%b} {round(min(values))} to {round(max(values))} {unit}".rstrip()
        for day, values in list(days.items())[:_DAILY_RANGES]
    ]
    if ranges:
        lines.append(f"Daily range: {'; '.join(ranges)}")
    return lines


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
    sections = [", ".join(parts)] if parts else []
    zone = _zone((current.get("location") or {}).get("timezone"))
    sections.extend(_forecast_lines(answer, zone))
    service = answer.get("service")
    if isinstance(service, str) and service:
        sections.append(f"Source: {service}")
    return ". ".join(sections)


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
    instance keeps searches off any third party's logs, consistent with sotto's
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
        weather_timeout: The budget in seconds for the whole weather lookup, retries
            included. It runs alongside the main query, so it never delays the results
            past this.
    """

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
        weather_timeout: float = _WEATHER_BUDGET_S,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._timeout = timeout
        self._weather_timeout = weather_timeout

    async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
        """Query SearXNG and return up to ``max_results`` mapped hits.

        Arguments:
            query: The validated, non-empty search string.
            max_results: The clamped maximum number of hits to return.

        Returns:
            Answers and infoboxes first, then the ordinary hits, capped at
            ``max_results``.

        Raises:
            SearchBlockedError: No hit came back and SearXNG reported unresponsive
                engines.
        """
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            places = weather_candidates(query)
            general, weather = await asyncio.gather(
                self._get(client, {"q": query, "format": "json"}),
                self._weather(client, places) if places else _none(),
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
        combined = leading + hits
        if not combined and general.get("unresponsive_engines"):
            raise SearchBlockedError
        return combined[:max_results]

    async def _get(self, client: httpx.AsyncClient, params: dict[str, str]) -> dict[str, Any]:
        response = await client.get(f"{self._base_url}/search", params=params)
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    async def _weather(self, client: httpx.AsyncClient, places: list[str]) -> dict[str, Any] | None:
        """Ask only the weather engine, place by place, until one answers.

        Arguments:
            client: The client to query with.
            places: The candidate place names, best first.

        Returns:
            The first response that carries an answer, or None when none does, a call
            fails, or the budget runs out.
        """
        try:
            async with asyncio.timeout(self._weather_timeout):
                for place in places:
                    payload = await self._get(
                        client, {"q": place, "format": "json", "engines": _WEATHER_ENGINE}
                    )
                    if payload.get("answers"):
                        return payload
        except Exception:
            logger.warning("web_search: weather lookup failed", exc_info=True)
        return None


async def _none() -> None:
    return None
