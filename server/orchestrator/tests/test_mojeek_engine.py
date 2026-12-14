# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the SearXNG engine that queries the official Mojeek Search API.

The engine lives in ``deploy/searxng/engines/mojeekapi.py`` and runs inside the
SearXNG container, where it imports ``searx.exceptions`` and
``searx.result_types``. Those packages are not installed here, so the fixture below
registers a minimal stand-in for exactly the names the engine imports (an exception
hierarchy and a result list). Everything else is the real engine module, loaded from
its file. No network and no key: the fixture response follows the shape documented at
https://www.mojeek.com/support/api/search/json_response.html.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_ENGINE = _REPO / "deploy" / "searxng" / "engines" / "mojeekapi.py"
_FIXTURE = Path(__file__).parent / "fixtures" / "mojeek_api_search.json"
_KEY = "tk-9f3c1a7e"


class _SearxException(Exception):
    pass


class _AccessDenied(_SearxException):
    def __init__(self, suspended_time: int | None = None, message: str = "Access denied") -> None:
        self.message = message
        self.suspended_time = suspended_time
        super().__init__(message)


class _TooManyRequests(_AccessDenied):
    def __init__(
        self, suspended_time: int | None = None, message: str = "Too many request"
    ) -> None:
        super().__init__(suspended_time, message)


class _ApiException(_SearxException):
    pass


@dataclass
class _MainResult:
    url: str
    title: str
    content: str


class _EngineResults(list[Any]):
    class types:  # mirrors searx.result_types.EngineResults.types
        MainResult = _MainResult

    def add(self, result: Any) -> None:
        self.append(result)


class _Resp:
    def __init__(self, status: int, body: Any, text: str | None = None) -> None:
        self.status_code = status
        self._body = body
        self.text = text if text is not None else json.dumps(body)

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[types.ModuleType]:
    """Load the engine file with the two ``searx`` modules it imports stubbed."""
    exceptions = types.ModuleType("searx.exceptions")
    exceptions.SearxEngineAPIException = _ApiException  # type: ignore[attr-defined]
    exceptions.SearxEngineAccessDeniedException = _AccessDenied  # type: ignore[attr-defined]
    exceptions.SearxEngineTooManyRequestsException = _TooManyRequests  # type: ignore[attr-defined]
    result_types = types.ModuleType("searx.result_types")
    result_types.EngineResults = _EngineResults  # type: ignore[attr-defined]
    package = types.ModuleType("searx")
    monkeypatch.setitem(sys.modules, "searx", package)
    monkeypatch.setitem(sys.modules, "searx.exceptions", exceptions)
    monkeypatch.setitem(sys.modules, "searx.result_types", result_types)
    monkeypatch.delenv("MOJEEK_API_KEY", raising=False)
    spec = importlib.util.spec_from_file_location("mojeekapi_under_test", _ENGINE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module


def _params(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"pageno": 1, "safesearch": 0, "time_range": None, "headers": {}}
    base.update(over)
    return base


def _keyed(engine: types.ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOJEEK_API_KEY", _KEY)
    assert engine.setup({}) is True


def _query(params: dict[str, Any]) -> dict[str, list[str]]:
    return parse_qs(urlsplit(params["url"]).query, keep_blank_values=True)


def test_setup_keeps_the_engine_registered_without_a_key(engine: types.ModuleType) -> None:
    """No key: setup returns True so SearXNG keeps the engine and can report it."""
    assert engine.setup({}) is True
    assert engine.api_key == ""


def test_request_without_a_key_raises_before_building_a_url(engine: types.ModuleType) -> None:
    """No key: request raises a fixed message, makes no URL and never echoes a key."""
    engine.setup({})
    params = _params()
    with pytest.raises(_ApiException, match=r"^Mojeek API key not set$"):
        engine.request("hello", params)
    assert "url" not in params


def test_setup_ignores_a_blank_key(
    engine: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOJEEK_API_KEY", "   ")
    assert engine.setup({}) is True
    assert engine.api_key == ""
    with pytest.raises(_ApiException):
        engine.request("hello", _params())


def test_setup_reads_the_key_from_the_environment(
    engine: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOJEEK_API_KEY", f" {_KEY}\n")
    assert engine.setup({}) is True
    assert engine.api_key == _KEY


def test_request_sends_only_what_the_api_needs(
    engine: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _keyed(engine, monkeypatch)
    params = _params()
    engine.request("iroh quic & más", params)
    url = urlsplit(params["url"])
    assert (url.scheme, url.netloc, url.path) == ("https", "api.mojeek.com", "/search")
    assert _query(params) == {
        "q": ["iroh quic & más"],
        "api_key": [_KEY],
        "fmt": ["json"],
        "t": ["10"],
        "s": ["1"],
    }
    assert params["headers"] == {}
    assert not params.get("cookies")


def test_request_pages_and_filters(
    engine: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _keyed(engine, monkeypatch)
    params = _params(pageno=3, safesearch=2, time_range="month")
    engine.request("q", params)
    query = _query(params)
    assert query["s"] == ["21"]
    assert query["safe"] == ["1"]
    assert query["since"] == ["month"]


def test_request_handles_http_errors_itself(
    engine: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SearXNG logs the full URL (with the key) when it raises on an HTTP error."""
    _keyed(engine, monkeypatch)
    params = _params()
    engine.request("q", params)
    assert params["raise_for_httperror"] is False


def test_response_maps_results(engine: types.ModuleType) -> None:
    body = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    results = engine.response(_Resp(200, body))
    assert [(r.url, r.title) for r in results] == [
        ("https://www.iroh.computer/docs/overview", "Overview | iroh"),
        ("https://github.com/n0-computer/iroh", "n0-computer/iroh: peer-to-peer QUIC"),
    ]
    assert results[0].content.startswith("Iroh is a library")


def test_response_with_no_results_is_empty(engine: types.ModuleType) -> None:
    body = {"response": {"status": "OK", "head": {}, "results": []}}
    assert list(engine.response(_Resp(200, body))) == []
    assert list(engine.response(_Resp(200, {"response": {"status": "OK"}}))) == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, _AccessDenied),
        (402, _AccessDenied),
        (403, _AccessDenied),
        (429, _TooManyRequests),
        (500, _ApiException),
        (503, _ApiException),
    ],
)
def test_response_maps_http_errors(
    engine: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    expected: type[Exception],
) -> None:
    _keyed(engine, monkeypatch)
    resp = _Resp(status, {"response": {"status": "ERROR"}})
    with pytest.raises(expected) as caught:
        engine.response(resp)
    assert type(caught.value) is expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("ERROR: Daily Limit Reached", _TooManyRequests),
        ("ERROR: Rate Limit Exceeded", _TooManyRequests),
        ("ERROR: Invalid API Key", _AccessDenied),
        ("ERROR: Unauthorised", _AccessDenied),
        ("ERROR: Daily credit limit reached", _AccessDenied),
        ("ERROR: Rate limit exceeded for API key", _TooManyRequests),
        ("ERROR: something new", _ApiException),
    ],
)
def test_response_maps_error_status_in_the_body(
    engine: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    expected: type[Exception],
) -> None:
    _keyed(engine, monkeypatch)
    body = {"response": {"status": f"{message} {_KEY}"}}
    with pytest.raises(expected) as caught:
        engine.response(_Resp(200, body))
    assert type(caught.value) is expected
    assert _KEY not in str(caught.value)


def test_response_rejects_a_body_that_is_not_json(engine: types.ModuleType) -> None:
    with pytest.raises(_ApiException):
        engine.response(_Resp(200, ValueError("not json"), text="<html>"))


def test_engine_source_reads_the_key_only_from_the_environment() -> None:
    source = _ENGINE.read_text(encoding="utf-8")
    assert "MOJEEK_API_KEY" in source
    assert "os.environ" in source or "os.getenv" in source
    # No literal key assignment: api_key is only ever set from the environment.
    assert 'api_key = "' not in source.replace('api_key = ""', "")
    assert "api_key: str = " not in source.replace('api_key: str = ""', "")


def test_settings_hold_no_api_key_and_register_the_engine() -> None:
    text = (_REPO / "deploy/searxng/settings.yml").read_text(encoding="utf-8")
    settings = yaml.safe_load(text)
    assert "api_key" not in text.replace("MOJEEK_API_KEY", "")
    assert "MOJEEK_API_KEY" not in settings["engines"].__repr__()
    engines = {e["name"]: e for e in settings["engines"]}
    assert engines["mojeekapi"]["engine"] == "mojeekapi"
    assert engines["mojeekapi"]["disabled"] is False
    # The request URL carries the key, and SearXNG logs URLs at debug level.
    assert settings.get("general", {}).get("debug") is False
