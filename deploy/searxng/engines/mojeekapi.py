# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""SearXNG engine for the official Mojeek Search API.

SearXNG's bundled ``mojeek`` engine scrapes the public web page, which Mojeek
blocks as a bot. This engine calls the paid API instead:
https://www.mojeek.com/support/api/search/request_parameters.html

It is mounted read-only into the container at
``/usr/local/searxng/searx/engines/mojeekapi.py`` (see ``compose.yml``) and
registered in ``settings.yml`` with ``engine: mojeekapi``.

The key comes only from the ``MOJEEK_API_KEY`` environment variable, never from
``settings.yml``. The API takes the key as a ``api_key`` URL parameter, so the
request URL is a secret: this engine turns off SearXNG's raise-on-HTTP-error
(which logs the URL) and maps errors itself, with fixed messages that never echo
the URL or the response body. With no key the engine stays registered: ``setup``
returns ``True`` and ``request`` raises before any HTTP call, so SearXNG lists
``mojeekapi`` in ``unresponsive_engines`` and the orchestrator reports search as
unavailable instead of an empty result. SearXNG records the exception's class name
as the reason and does not suspend the engine for this class.
"""

from __future__ import annotations

import os
import typing as t
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from searx.exceptions import (
    SearxEngineAccessDeniedException,
    SearxEngineAPIException,
    SearxEngineTooManyRequestsException,
)
from searx.result_types import EngineResults

if t.TYPE_CHECKING:
    from searx.extended_types import SXNG_Response
    from searx.search.processors import OnlineParams

about = {
    "website": "https://www.mojeek.com/services/search/web-search-api/",
    "wikidata_id": "Q3095593",
    "official_api_documentation": "https://www.mojeek.com/support/api/search/request_parameters.html",
    "use_official_api": True,
    "require_api_key": True,
    "results": "JSON",
}

categories = ["general", "web"]
paging = True
safesearch = True
time_range_support = True

api_key: str = ""
"""Set by :py:func:`setup` from ``MOJEEK_API_KEY``. Never put a key in a settings file."""

base_url = "https://api.mojeek.com/search"
results_per_page = 10
"""Results per request. Ten is the default and what the lowest paid plan allows."""

_ENV_VAR = "MOJEEK_API_KEY"
_SINCE = {"day": "day", "month": "month", "year": "year"}


def setup(_: dict[str, t.Any]) -> bool:
    """Read the key from the environment. Always ``True``: a missing key must surface."""
    global api_key  # noqa: PLW0603 - SearXNG engines keep their state in module globals
    api_key = os.environ.get(_ENV_VAR, "").strip()
    return True


def request(query: str, params: OnlineParams) -> None:
    """Build the API request: the query, the key and paging, nothing else."""
    if not api_key:
        # Raised before any URL exists, so no HTTP call is made. SearXNG records the
        # engine as unresponsive, which the orchestrator turns into search unavailable.
        raise SearxEngineAPIException("Mojeek API key not set")
    args: dict[str, str | int] = {
        "q": query,
        "api_key": api_key,
        "fmt": "json",
        "t": results_per_page,
        "s": (params["pageno"] - 1) * results_per_page + 1,
    }
    if params["safesearch"]:
        args["safe"] = 1
    time_range = params["time_range"]
    if time_range == "week":
        args["since"] = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y%m%d")
    elif time_range in _SINCE:
        args["since"] = _SINCE[time_range]
    params["url"] = f"{base_url}?{urlencode(args)}"
    # The default raise logs the full URL, which holds the key. response() maps errors.
    params["raise_for_httperror"] = False


def _classify(status_code: int, message: str) -> Exception | None:
    """Return the SearXNG exception for an error, or ``None`` when the call succeeded."""
    lowered = message.lower()
    denied = status_code in (401, 402, 403) or any(
        word in lowered for word in ("key", "auth", "denied", "forbidden", "credit", "payment")
    )
    # "Daily credit limit" is an exhausted account, not a transient rate limit.
    out_of_credit = "credit" in lowered or "payment" in lowered
    if status_code == 429 or ("limit" in lowered and not out_of_credit):
        return SearxEngineTooManyRequestsException(message="Mojeek API rate or daily limit reached")
    if denied:
        return SearxEngineAccessDeniedException(message="Mojeek API key rejected or out of credit")
    if status_code >= 400 or message.upper() != "OK":
        return SearxEngineAPIException("Mojeek API error")
    return None


def response(resp: SXNG_Response) -> EngineResults:
    """Turn the API's JSON into results, or raise a SearXNG error with a fixed message."""
    try:
        body = resp.json()
        payload = body["response"] if isinstance(body, dict) else {}
        status = str(payload.get("status", "")) if isinstance(payload, dict) else ""
    except (ValueError, KeyError, TypeError):
        body, payload, status = None, {}, ""
    error = _classify(resp.status_code, status or ("" if resp.status_code < 400 else "ERROR"))
    if error is not None:
        raise error
    if not isinstance(payload, dict):
        raise SearxEngineAPIException("Mojeek API error")
    results = EngineResults()
    for item in payload.get("results") or []:
        results.add(
            results.types.MainResult(
                url=item.get("url", ""),
                title=item.get("title", ""),
                content=item.get("desc", ""),
            )
        )
    return results
