# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for resolving a turn's tools from layered policy (tools.md sections 4.2, 5).

Text and voice turns both take their callable tools, confirm overrides, and peer
from the ``tool_policy`` rows through :func:`orchestrator.turn_tools.apply_turn_tools`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest

from orchestrator import voice
from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.audit import InMemoryAuditLog
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ToolCall, ToolResult, ToolSpec, TurnContext
from orchestrator.store import InMemoryChatStore
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import Transcript
from orchestrator.tts.testing import ScriptedTtsClient
from orchestrator.turn_tools import apply_turn_tools, normalize_peer
from voice_helpers import run_turn


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryChatStore:
    """Swap the process store for a fresh in-memory one per test."""
    fresh = InMemoryChatStore()
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


def _empty_ctx() -> TurnContext:
    return TurnContext(
        chat_id=None, project_id=None, history=[], enabled_tools=[], disabled_tools=[]
    )


def test_apply_turn_tools_fills_confirm_overrides_and_peer(
    isolated_store: InMemoryChatStore,
) -> None:
    project = isolated_store.create_project("work")
    chat = isolated_store.create_chat(project.id)
    isolated_store.set_tool_policy("set_timer", "global", None, True, confirm="always")
    isolated_store.set_tool_policy("send_sms", "project", project.id, False, confirm="never")
    isolated_store.set_tool_policy("place_call", "chat", chat.id, False, confirm="always")
    ctx = _empty_ctx()

    apply_turn_tools(
        ctx,
        isolated_store,
        project_id=project.id,
        chat_id=chat.id,
        peer_id="peer-abc",
        web_search_configured=False,
        dispatch_enabled=True,
    )

    assert "set_timer" in {t.name for t in ctx.enabled_tools}
    assert "send_sms" in {t.name for t in ctx.disabled_tools}
    assert ctx.confirm_overrides_global == {"set_timer": "always"}
    assert ctx.confirm_overrides_project == {"send_sms": "never"}
    assert ctx.confirm_overrides_chat == {"place_call": "always"}
    assert ctx.peer_id == "peer-abc"


def test_apply_turn_tools_without_dispatch_exposes_catalog_only(
    isolated_store: InMemoryChatStore,
) -> None:
    project = isolated_store.create_project("work")
    isolated_store.set_tool_policy("set_timer", "global", None, True, confirm="always")
    ctx = _empty_ctx()

    apply_turn_tools(
        ctx,
        isolated_store,
        project_id=project.id,
        chat_id=None,
        peer_id="peer-abc",
        web_search_configured=False,
        dispatch_enabled=False,
    )

    assert ctx.dispatch_enabled is False
    assert ctx.enabled_tools == []
    assert "set_timer" in {t.name for t in ctx.disabled_tools}
    assert all(not t.enabled for t in ctx.disabled_tools)
    assert ctx.confirm_overrides_global == {"set_timer": "always"}
    assert ctx.peer_id == "peer-abc"


def test_normalize_peer_strips_and_blanks_to_none() -> None:
    assert normalize_peer(None) is None
    assert normalize_peer("   ") is None
    assert normalize_peer(" peer-1 ") == "peer-1"


async def test_text_turn_offers_globally_enabled_tool(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", _RecordingDispatcher())
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    scripted = ScriptedModelClient(matcher=lambda _r: ScriptedStep(text="ok"))
    app.dependency_overrides[get_model_client] = lambda: scripted
    try:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    assert "set_timer" in {t.name for t in scripted.calls[0].tools}


@pytest.fixture
def voice_scripted() -> Iterator[ScriptedModelClient]:
    stt = ScriptedSttClient(
        [Transcript(text="set a timer", duration=1.0, model="parakeet-tdt-0.6b-v2")]
    )
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])
    model = ScriptedModelClient(matcher=lambda _r: ScriptedStep(text="Done."))
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[voice.get_model_client] = lambda: model
    yield model
    app.dependency_overrides.pop(get_stt_client, None)
    app.dependency_overrides.pop(get_tts_client, None)
    app.dependency_overrides.pop(voice.get_model_client, None)


async def test_voice_turn_offers_globally_enabled_tool(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    voice_scripted: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", _RecordingDispatcher())
    isolated_store.set_tool_policy("set_timer", "global", None, True)

    post, _audio, _events = await run_turn(client, "tools-voice-turn")

    assert post.status_code == 200
    assert "set_timer" in {t.name for t in voice_scripted.calls[0].tools}


async def test_text_turn_without_dispatcher_offers_no_callable_tools(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", None)
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    scripted = ScriptedModelClient(matcher=lambda _r: ScriptedStep(text="ok"))
    app.dependency_overrides[get_model_client] = lambda: scripted
    try:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    assert scripted.calls[0].tools == []


async def test_voice_turn_without_dispatcher_offers_no_callable_tools(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    voice_scripted: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", None)
    isolated_store.set_tool_policy("set_timer", "global", None, True)

    post, _audio, _events = await run_turn(client, "tools-voice-off")

    assert post.status_code == 200
    assert voice_scripted.calls[0].tools == []


class _RecordingDispatcher:
    def __init__(self) -> None:
        self.seen: list[tuple[ToolCall, bool]] = []

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        self.seen.append((call, requires_confirmation))
        return ToolResult(status="ok", output={"sent": True})


async def test_high_risk_never_override_reaches_dispatch(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_store.set_tool_policy("send_sms", "global", None, True, confirm="never")
    dispatcher = _RecordingDispatcher()
    audit = InMemoryAuditLog()
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", dispatcher)
    monkeypatch.setattr("orchestrator.main._audit_log", audit)
    call = ToolCall("call_1", "send_sms", {"to": "+15550100", "body": "hi"})
    scripted = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[call], finish_reason="tool_calls"),
            ScriptedStep(text="Sent."),
        ]
    )
    app.dependency_overrides[get_model_client] = lambda: scripted
    try:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "sotto", "messages": [{"role": "user", "content": "text her"}]},
            headers={"X-Sotto-Peer": "peer-xyz"},
        )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    assert dispatcher.seen == [(call, False)]
    (record,) = audit.list_invocations().items
    assert record.requires_confirmation is False
    assert record.peer_id == "peer-xyz"


async def test_voice_turn_carries_confirm_overrides_and_peer(
    client: httpx.AsyncClient,
    isolated_store: InMemoryChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_store.set_tool_policy("send_sms", "global", None, True, confirm="never")
    dispatcher = _RecordingDispatcher()
    audit = InMemoryAuditLog()
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", dispatcher)
    monkeypatch.setattr("orchestrator.main._audit_log", audit)
    call = ToolCall("call_1", "send_sms", {"to": "+15550100", "body": "hi"})
    model = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[call], finish_reason="tool_calls"),
            ScriptedStep(text="Sent."),
        ]
    )
    stt = ScriptedSttClient(
        [Transcript(text="text her", duration=1.0, model="parakeet-tdt-0.6b-v2")]
    )
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[voice.get_model_client] = lambda: model
    try:
        post, _audio, _events = await run_turn(
            client, "voice-confirm-peer", extra_headers={"X-Sotto-Peer": " peer-voice "}
        )
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
        app.dependency_overrides.pop(voice.get_model_client, None)

    assert post.status_code == 200
    assert dispatcher.seen == [(call, False)]
    (record,) = audit.list_invocations().items
    assert record.requires_confirmation is False
    assert record.peer_id == "peer-voice"
