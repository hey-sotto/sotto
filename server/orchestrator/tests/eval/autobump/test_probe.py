# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The production switcher probe (#53). No socket is opened."""

from __future__ import annotations

from typing import Any

import pytest

from orchestrator.eval.autobump.probe import LoopbackProbe, post_json

ORCH = "http://127.0.0.1:8000"
READY = {"status": "ready", "model": {"name": "m-a:latest", "state": "loaded", "ready": True}}


class FakeHttp:
    def __init__(self, data: Any = None, error: Exception | None = None) -> None:
        self.data, self.error, self.urls = data, error, []

    def get_json(self, url: str, timeout: float) -> Any:
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.data


def probe(http: FakeHttp) -> LoopbackProbe:
    return LoopbackProbe(ORCH, http=http, post=lambda *a: {}, peer_id=lambda: "ab")  # type: ignore[arg-type]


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


def test_one_token_completion_goes_through_the_orchestrator_route() -> None:
    seen: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        seen.append((url, headers, payload))
        return {"choices": [{"message": {"content": "x"}}]}

    p = LoopbackProbe(ORCH, http=FakeHttp(), post=post, peer_id=lambda: "ab" * 32)
    assert p.complete_one_token("m-a:latest") is True
    url, headers, payload = seen[0]
    assert url == f"{ORCH}/v1/chat/completions"
    assert headers["X-Sotto-Peer"] == "ab" * 32  # the Mac's own endpoint id, as the mac-app does
    assert payload["model"] == "sotto" and payload["max_tokens"] == 1
    assert payload["store"] is False and payload["stream"] is False


@pytest.mark.parametrize("answer", [{}, {"choices": []}, {"error": {"message": "x"}}])
def test_one_token_completion_is_false_on_an_odd_answer(answer: dict[str, Any]) -> None:
    p = LoopbackProbe(ORCH, http=FakeHttp(), post=lambda *a: answer, peer_id=lambda: "ab")
    assert p.complete_one_token("m") is False


def test_one_token_completion_is_false_when_the_peer_or_the_call_fails() -> None:
    def no_peer() -> str:
        raise OSError("no sidecar")

    def bad(*a: Any) -> dict[str, Any]:
        raise OSError("down")

    ok = {"choices": [{}]}
    assert (
        LoopbackProbe(
            ORCH, http=FakeHttp(), post=lambda *a: ok, peer_id=no_peer
        ).complete_one_token("m")
        is False
    )
    assert (
        LoopbackProbe(ORCH, http=FakeHttp(), post=bad, peer_id=lambda: "ab").complete_one_token("m")
        is False
    )


def test_non_loopback_urls_are_refused() -> None:
    with pytest.raises(ValueError):
        LoopbackProbe("http://example.invalid:8000", peer_id=lambda: "ab")
    with pytest.raises(ValueError):
        post_json("https://127.0.0.1/x", {}, {}, 1.0)
