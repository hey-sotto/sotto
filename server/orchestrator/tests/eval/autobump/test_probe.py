# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The production switcher probe (#53). No socket is opened."""

from __future__ import annotations

from typing import Any

import pytest

from orchestrator.eval.autobump.probe import LoopbackProbe, post_json

ORCH, OLLAMA = "http://127.0.0.1:8000", "http://127.0.0.1:11434"
READY = {"status": "ready", "model": {"name": "m-a:latest", "state": "loaded", "ready": True}}


class FakeHttp:
    def __init__(self, data: Any = None, error: Exception | None = None) -> None:
        self.data, self.error, self.urls = data, error, []

    def get_json(self, url: str, timeout: float) -> Any:
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.data


def probe(http: FakeHttp, post: Any = None) -> LoopbackProbe:
    return LoopbackProbe(ORCH, OLLAMA, http=http, post=post or (lambda *a: {}))  # type: ignore[arg-type]


def test_health_loaded_reads_the_ready_route() -> None:
    http = FakeHttp(READY)
    assert probe(http).health_loaded("m-a") is True  # a bare tag matches `:latest`
    assert http.urls == [f"{ORCH}/health/ready"]


@pytest.mark.parametrize(
    "data",
    [
        {"status": "ready"},
        {"status": "ready", "model": {"name": "m-a:latest", "state": "loading", "ready": False}},
        {"status": "ready", "model": {"name": "other:1", "state": "loaded", "ready": True}},
        {"status": "ready", "model": "loaded"},
    ],
)
def test_health_loaded_is_false_unless_the_model_is_loaded(data: Any) -> None:
    assert probe(FakeHttp(data)).health_loaded("m-a") is False


def test_health_loaded_is_false_on_error() -> None:
    assert probe(FakeHttp(error=OSError("down"))).health_loaded("m-a") is False


def test_one_token_completion_asks_for_one_token() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        seen.append((url, payload))
        return {"response": "x", "done": True}

    assert probe(FakeHttp(), post).complete_one_token("m-a:latest") is True
    url, payload = seen[0]
    assert url == f"{OLLAMA}/api/generate"
    assert payload["options"] == {"num_predict": 1} and payload["model"] == "m-a:latest"


def test_one_token_completion_is_false_on_error_or_odd_answer() -> None:
    def bad(*a: Any) -> dict[str, Any]:
        raise OSError("down")

    assert probe(FakeHttp(), bad).complete_one_token("m") is False
    assert probe(FakeHttp(), lambda *a: {"error": "x"}).complete_one_token("m") is False


def test_non_loopback_urls_are_refused() -> None:
    with pytest.raises(ValueError):
        LoopbackProbe("http://example.invalid:8000", OLLAMA)
    with pytest.raises(ValueError):
        post_json("https://127.0.0.1/x", {}, 1.0)
