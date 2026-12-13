# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the ``X-Sotto-Think`` completion header (api.md 7.7, 9.1).

The header turns on the model's reasoning for one typed turn. It is validated before
any side effect, and ignored when the reply will be spoken.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest

from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.store import InMemoryChatStore


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryChatStore:
    fresh = InMemoryChatStore()
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    monkeypatch.setattr("orchestrator.main._audit_log", None)
    return fresh


@pytest.fixture
def scripted_model() -> Iterator[ScriptedModelClient]:
    model = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text="Hello."))
    app.dependency_overrides[get_model_client] = lambda: model
    yield model
    app.dependency_overrides.pop(get_model_client, None)


def _body(*, stream: bool = False) -> dict[str, Any]:
    return {
        "model": "sotto",
        "stream": stream,
        "messages": [{"role": "user", "content": "hi"}],
    }


@pytest.mark.parametrize("value", ["1", "true", "YES", " yes "])
@pytest.mark.parametrize("stream", [False, True], ids=["buffered", "streamed"])
async def test_think_values_1_true_yes_are_accepted(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    value: str,
    stream: bool,
) -> None:
    response = await client.post(
        "/v1/chat/completions", json=_body(stream=stream), headers={"X-Sotto-Think": value}
    )

    assert response.status_code == 200, response.text
    assert scripted_model.calls[0].think is True


@pytest.mark.parametrize("value", ["", "   "], ids=["empty", "whitespace"])
async def test_blank_think_header_is_absent(
    client: httpx.AsyncClient, scripted_model: ScriptedModelClient, value: str
) -> None:
    response = await client.post(
        "/v1/chat/completions", json=_body(), headers={"X-Sotto-Think": value}
    )

    assert response.status_code == 200, response.text
    assert scripted_model.calls[0].think is False


@pytest.mark.parametrize("value", ["0", "false", "on", "2"])
async def test_other_think_values_are_400_invalid_think(
    client: httpx.AsyncClient, scripted_model: ScriptedModelClient, value: str
) -> None:
    response = await client.post(
        "/v1/chat/completions", json=_body(), headers={"X-Sotto-Think": value}
    )

    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_think"
    assert error["param"] == "X-Sotto-Think"
    assert error["type"] == "invalid_request_error"


@pytest.mark.parametrize("stream", [False, True], ids=["buffered", "streamed"])
async def test_invalid_think_has_no_side_effects(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    isolated_store: InMemoryChatStore,
    stream: bool,
) -> None:
    response = await client.post(
        "/v1/chat/completions",
        json=_body(stream=stream),
        headers={"X-Sotto-Think": "nope", "X-Sotto-Turn-Id": "01JTESTTURN0000000000000AB"},
    )

    assert response.status_code == 400, response.text
    assert scripted_model.calls == []
    assert isolated_store.list_chats().items == []


async def test_think_ignored_when_voice_header_set(
    client: httpx.AsyncClient, scripted_model: ScriptedModelClient
) -> None:
    response = await client.post(
        "/v1/chat/completions",
        json=_body(),
        headers={"X-Sotto-Think": "1", "X-Sotto-Voice": "1"},
    )

    assert response.status_code == 200, response.text
    assert scripted_model.calls[0].think is False


async def test_no_header_sends_think_false(
    client: httpx.AsyncClient, scripted_model: ScriptedModelClient
) -> None:
    response = await client.post("/v1/chat/completions", json=_body())

    assert response.status_code == 200, response.text
    assert scripted_model.calls[0].think is False


async def test_invalid_think_on_a_replayed_turn_is_the_same_400(
    client: httpx.AsyncClient, scripted_model: ScriptedModelClient
) -> None:
    """A retry of a keyed turn is refused like a fresh one, not replayed."""
    turn = {"X-Sotto-Turn-Id": "01JTESTTURN0000000000000AB"}
    first = await client.post("/v1/chat/completions", json=_body(), headers=turn)
    assert first.status_code == 200, first.text

    retry = await client.post(
        "/v1/chat/completions", json=_body(), headers={**turn, "X-Sotto-Think": "nope"}
    )

    assert retry.status_code == 400, retry.text
    assert retry.json()["error"]["code"] == "invalid_think"
