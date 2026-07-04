# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Regression tests for the Phase 1 -> main review findings (PR #127).

Each test pins one confirmed finding so the gate catches a regression:
- #1 non-streaming backend error -> 502 and not persisted; finish_reason echoed.
- #2 sotto-auto escalates to quality on a high-risk tool (full-context routing).
- #4 an unexpected fault returns the OpenAI error envelope, not plaintext.
- #5 SqlChatStore checks chat existence before decoding the cursor (404 vs 400).

(#3 server/.env.example existence is structural; #6 ollama truncation is covered
in test_ollama_client.py.)
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from orchestrator.main import app, get_model_client, store
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import Completed, ModelEvent, ModelRequest
from orchestrator.schemas import Usage
from orchestrator.sql_store import build_store


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """ASGI-backed client. raise_app_exceptions=False so a handled 500 is returned."""
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _use(factory) -> None:
    app.dependency_overrides[get_model_client] = factory


def _reset() -> None:
    app.dependency_overrides.pop(get_model_client, None)


async def test_non_streaming_backend_error_is_502_and_not_persisted(
    http: httpx.AsyncClient,
) -> None:
    """A turn whose backend yields finish_reason 'error' is a 502, not a 200, and
    the bogus assistant message is never written to the canonical store (#1)."""
    _use(lambda: ScriptedModelClient([ScriptedStep(text="", finish_reason="error")]))
    project = store.create_project("review-err")
    chat = store.create_chat(project.id)
    try:
        resp = await http.post(
            "/v1/chat/completions",
            headers={"X-Sotto-Project-Id": project.id, "X-Sotto-Chat-Id": chat.id},
            json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
    finally:
        _reset()

    assert resp.status_code == 502
    error = resp.json()["error"]
    assert error["type"] == "upstream_error"
    assert error["code"] == "model_backend_unavailable"
    # The user turn is persisted (pre-generation), the failed assistant turn is not.
    roles = [m.role for m in store.list_messages(chat.id).items]
    assert roles == ["user"]


async def test_non_streaming_finish_reason_is_echoed(http: httpx.AsyncClient) -> None:
    """A truncated turn reports finish_reason 'length', not a defaulted 'stop' (#1)."""
    _use(lambda: ScriptedModelClient([ScriptedStep(text="partial", finish_reason="length")]))
    try:
        resp = await http.post(
            "/v1/chat/completions",
            json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
    finally:
        _reset()

    assert resp.status_code == 200
    assert resp.json()["choices"][0]["finish_reason"] == "length"


async def test_sotto_auto_escalates_to_quality_on_high_risk_tool(
    http: httpx.AsyncClient,
) -> None:
    """sotto-auto routes a high-risk-tool turn to quality, decided on the full
    context (enabled tools populated). The bug routed it to fast (#2)."""
    project = store.create_project("review-auto", tool_overrides={"send_sms": True})
    _use(lambda: ScriptedModelClient([ScriptedStep(text="ok")]))
    try:
        resp = await http.post(
            "/v1/chat/completions",
            headers={"X-Sotto-Project-Id": project.id},
            json={"model": "sotto-auto", "messages": [{"role": "user", "content": "hi"}]},
        )
    finally:
        _reset()

    assert resp.status_code == 200
    assert resp.json()["model"] == "sotto-quality"


class _FailingClient:
    """A model client whose stream raises an unexpected (non-handled) fault."""

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        raise RuntimeError("backend blew up")
        yield Completed("stop", Usage())  # pragma: no cover - makes this a generator

    async def health(self) -> bool:
        return True


async def test_unexpected_exception_returns_enveloped_500(http: httpx.AsyncClient) -> None:
    """An uncaught fault still returns the OpenAI error envelope, not plaintext (#4)."""
    _use(_FailingClient)
    try:
        resp = await http.post(
            "/v1/chat/completions",
            json={"model": "sotto-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
    finally:
        _reset()

    assert resp.status_code == 500
    error = resp.json()["error"]
    assert error["type"] == "server_error"
    assert error["code"] == "internal_error"


async def test_empty_project_id_filter_returns_all_chats(http: httpx.AsyncClient) -> None:
    """A present-but-empty ?project_id= is treated as absent (returns all chats),
    not an empty page from a WHERE project_id = '' filter (review follow-up)."""
    created = store.create_chat()

    resp = await http.get("/v1/chats", params={"project_id": ""})

    assert resp.status_code == 200
    assert created.id in {c["id"] for c in resp.json()["items"]}


def test_sql_store_unknown_chat_with_bad_cursor_is_keyerror(tmp_path) -> None:
    """An unknown chat plus a malformed cursor reports KeyError (404), not a
    ValueError (400) from decoding the cursor first (#5)."""
    sql_store = build_store(f"sqlite+pysqlite:///{tmp_path / 'review.db'}")
    with pytest.raises(KeyError):
        sql_store.list_messages("does-not-exist", cursor="!!!not-base64!!!")
