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

import logging
from dataclasses import dataclass
from typing import Protocol

import httpx

from orchestrator.model.types import ToolCall, ToolResult, ToolSpec
from orchestrator.tool_dispatch import ServerToolFn

logger = logging.getLogger(__name__)

_DEFAULT_MAX_RESULTS = 5
_MAX_RESULTS_CAP = 10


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


class SearxngBackend:
    """A :class:`SearchBackend` backed by a self-hosted SearXNG JSON endpoint.

    SearXNG is a self-hostable metasearch engine, so pointing web_search at your own
    instance keeps searches off any third party's logs, consistent with SOTTO's
    posture. It queries ``GET {base_url}/search?q=...&format=json`` and maps the JSON
    results onto :class:`SearchResult`.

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
            The mapped hits, most relevant first.
        """
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            response = await client.get(
                f"{self._base_url}/search", params={"q": query, "format": "json"}
            )
            response.raise_for_status()
            payload = response.json()
        finally:
            if self._client is None:
                await client.aclose()
        hits: list[SearchResult] = []
        for item in (payload.get("results") or [])[:max_results]:
            hits.append(
                SearchResult(
                    title=item.get("title", ""),
                    url=item.get("url", ""),
                    snippet=item.get("content", ""),
                )
            )
        return hits
