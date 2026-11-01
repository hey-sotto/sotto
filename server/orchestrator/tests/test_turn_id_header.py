# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the ``X-Sotto-Turn-Id`` completion header (api.md 7.7, tools.md 3.2).

The phone speaks a confirmation only for a ``tool.invoke`` whose ``turn_id`` is the
id it sent with a voice turn, so the header must reach every ``tool.invoke`` that
turn dispatches, streamed or buffered. These drive the real completion route over
the real :class:`SidecarControlChannel`, with an in-memory phone that records each
``tool.invoke`` frame and answers it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest

from orchestrator import appctrl
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelRequest, ToolCall
from orchestrator.store import InMemoryChatStore
from orchestrator.tool_dispatch import SidecarToolDispatcher
from orchestrator.tools_channel import SidecarControlChannel

_PEER = "a1" * 32
_TURN_ID = "01JTESTTURN0000000000000AB"


class AnsweringPhone:
    """A control stream standing in for the phone: records invokes, answers them.

    It holds its answers until ``batch`` invokes are outstanding, then answers them
    all, so two turns can be made to have an invoke in flight at the same time. With
    ``answer`` false it never answers, as a phone that went quiet.
    """

    def __init__(self, *, batch: int = 1, answer: bool = True) -> None:
        self._batch = batch
        self._answer = answer
        self._held: list[dict[str, Any]] = []
        self.inbound: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.invokes: list[dict[str, Any]] = []
        self.cancels: list[dict[str, Any]] = []

    @property
    def peer_node_id(self) -> str:
        return _PEER

    async def send_frame(self, payload: bytes) -> None:
        message = appctrl.decode(payload)
        if message.get("type") == appctrl.TURN_CANCEL:
            self.cancels.append(message)
        if message.get("type") != appctrl.TOOL_INVOKE:
            return
        self.invokes.append(message)
        if not self._answer:
            return
        self._held.append(message)
        if len(self._held) < self._batch:
            return
        held, self._held = self._held, []
        for invoke in held:
            result = {
                "type": appctrl.TOOL_RESULT,
                "v": appctrl.CTRL_PROTOCOL_VERSION,
                "turn_id": invoke["turn_id"],
                "invocation_id": invoke["invocation_id"],
                "status": "ok",
                "output": {"level": 80},
                "error": None,
            }
            self.inbound.put_nowait(json.dumps(result).encode("utf-8"))

    async def recv_frame(self) -> bytes | None:
        return await self.inbound.get()

    async def aclose(self) -> None:
        self.inbound.put_nowait(None)


def _user_text(request: ModelRequest) -> str:
    """The latest user message as typed, without the note Sotto adds after it."""
    text = next(m.content or "" for m in reversed(request.messages) if m.role == "user")
    return text.split("\n\n[Sotto: ")[0]


def _two_battery_calls(request: ModelRequest) -> ScriptedStep:
    """Call get_battery twice, one step each, then answer; ids name the turn's message."""
    done = sum(1 for m in request.messages if m.role == "tool")
    if done >= 2:
        return ScriptedStep(text="Battery is fine.")
    tag = "a" if _user_text(request).endswith("turn a") else "b"
    call = ToolCall(id=f"call_{tag}_{done}", name="get_battery", arguments={})
    return ScriptedStep(tool_calls=[call], finish_reason="tool_calls")


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryChatStore:
    """A fresh store with get_battery switched on globally."""
    fresh = InMemoryChatStore()
    fresh.set_tool_policy("get_battery", "global", None, True)
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    monkeypatch.setattr("orchestrator.main._audit_log", None)
    return fresh


@pytest.fixture
def scripted_model() -> Iterator[ScriptedModelClient]:
    model = ScriptedModelClient(matcher=_two_battery_calls)
    app.dependency_overrides[get_model_client] = lambda: model
    yield model
    app.dependency_overrides.pop(get_model_client, None)


async def _wire_phone(
    monkeypatch: pytest.MonkeyPatch, phone: AnsweringPhone, **options: float
) -> SidecarControlChannel:
    """Attach ``phone`` to a started channel and make it the process dispatcher."""
    handed = asyncio.Event()

    async def attacher() -> AnsweringPhone:
        if handed.is_set():
            await asyncio.Event().wait()
        handed.set()
        return phone

    channel = SidecarControlChannel(attacher, **options)  # type: ignore[arg-type]
    await channel.start()
    for _ in range(100):
        if channel.peers:
            break
        await asyncio.sleep(0.01)
    assert channel.peers == (_PEER,)
    monkeypatch.setattr(
        "orchestrator.main._tool_dispatcher", SidecarToolDispatcher(channel=channel)
    )
    return channel


def _body(text: str, *, stream: bool) -> dict[str, Any]:
    return {
        "model": "sotto",
        "stream": stream,
        "messages": [{"role": "user", "content": text}],
    }


async def test_turn_id_header_reaches_every_tool_invoke_streaming(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    phone = AnsweringPhone()
    channel = await _wire_phone(monkeypatch, phone)
    try:
        response = await client.post(
            "/v1/chat/completions",
            json=_body("check turn a", stream=True),
            headers={"X-Sotto-Turn-Id": _TURN_ID},
        )
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    assert response.text.endswith("data: [DONE]\n\n")
    assert len(phone.invokes) == 2
    assert [i["turn_id"] for i in phone.invokes] == [_TURN_ID, _TURN_ID]


async def test_turn_id_header_reaches_every_tool_invoke_buffered(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    phone = AnsweringPhone()
    channel = await _wire_phone(monkeypatch, phone)
    try:
        response = await client.post(
            "/v1/chat/completions",
            json=_body("check turn a", stream=False),
            headers={"X-Sotto-Turn-Id": _TURN_ID},
        )
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "Battery is fine."
    assert [i["turn_id"] for i in phone.invokes] == [_TURN_ID, _TURN_ID]


async def test_turn_id_header_reaches_tool_invoke_on_a_voice_turn(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The phone's voice mode sends both headers on the same route."""
    phone = AnsweringPhone()
    channel = await _wire_phone(monkeypatch, phone)
    turn_id = "3f2a9c1e-5b7d-4e8f-9a0b-1c2d3e4f5a6b"
    try:
        response = await client.post(
            "/v1/chat/completions",
            json=_body("check turn a", stream=True),
            headers={"X-Sotto-Turn-Id": turn_id, "X-Sotto-Voice": "1"},
        )
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    assert [i["turn_id"] for i in phone.invokes] == [turn_id, turn_id]


async def test_turn_id_header_absent_keeps_fresh_ids(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    phone = AnsweringPhone()
    channel = await _wire_phone(monkeypatch, phone)
    try:
        response = await client.post(
            "/v1/chat/completions", json=_body("check turn a", stream=True)
        )
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    first, second = (i["turn_id"] for i in phone.invokes)
    assert first != second


@pytest.mark.parametrize("value", ["", "   "], ids=["empty", "whitespace"])
async def test_blank_turn_id_is_treated_as_absent(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    """A blank header is no header (as for the routing headers): fresh ids, no 400."""
    phone = AnsweringPhone()
    channel = await _wire_phone(monkeypatch, phone)
    try:
        response = await client.post(
            "/v1/chat/completions",
            json=_body("check turn a", stream=True),
            headers={"X-Sotto-Turn-Id": value},
        )
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    first, second = (i["turn_id"] for i in phone.invokes)
    assert first != second
    assert value.strip() not in (first, second)


async def test_timeout_turn_cancel_carries_the_header_turn_id(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool that times out cancels the turn under the phone's own turn id."""
    phone = AnsweringPhone(answer=False)
    channel = await _wire_phone(monkeypatch, phone, tool_timeout=0.05)
    try:
        response = await client.post(
            "/v1/chat/completions",
            json=_body("check turn a", stream=True),
            headers={"X-Sotto-Turn-Id": _TURN_ID},
        )
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    assert [i["turn_id"] for i in phone.invokes] == [_TURN_ID, _TURN_ID]
    assert [c["reason"] for c in phone.cancels] == ["timeout", "timeout"]
    assert [c["turn_id"] for c in phone.cancels] == [_TURN_ID, _TURN_ID]


async def test_cancel_turn_by_the_header_id_reaches_the_turns_invoke(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``cancel_turn`` with the header id cancels the invoke that turn has in flight."""
    phone = AnsweringPhone(answer=False)
    channel = await _wire_phone(monkeypatch, phone)
    try:
        turn = asyncio.create_task(
            client.post(
                "/v1/chat/completions",
                json=_body("check turn a", stream=False),
                headers={"X-Sotto-Turn-Id": _TURN_ID},
            )
        )
        for _ in range(200):
            if phone.invokes:
                break
            await asyncio.sleep(0.005)
        assert len(phone.invokes) == 1

        await channel.cancel_turn(_TURN_ID, "barge_in")

        # The cancelled invoke frees the loop, whose next invoke then waits again:
        # cancel that one too, and the turn ends.
        for _ in range(200):
            if len(phone.invokes) == 2:
                break
            await asyncio.sleep(0.005)
        await channel.cancel_turn(_TURN_ID, "barge_in")
        response = await asyncio.wait_for(turn, 2.0)
    finally:
        await channel.aclose()

    assert response.status_code == 200, response.text
    assert [c["turn_id"] for c in phone.cancels] == [_TURN_ID, _TURN_ID]
    assert [c["reason"] for c in phone.cancels] == ["barge_in", "barge_in"]
    assert [i["turn_id"] for i in phone.invokes] == [_TURN_ID, _TURN_ID]


@pytest.mark.parametrize("value", ["short", "has space id", "x" * 65, "bad/slash-123"])
async def test_invalid_turn_id_is_400_with_no_side_effect(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    isolated_store: InMemoryChatStore,
    value: str,
) -> None:
    response = await client.post(
        "/v1/chat/completions",
        json=_body("check turn a", stream=False),
        headers={"X-Sotto-Turn-Id": value},
    )

    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_turn_id"
    assert error["param"] == "X-Sotto-Turn-Id"
    assert error["type"] == "invalid_request_error"
    assert scripted_model.calls == []
    assert isolated_store.list_chats().items == []


async def test_concurrent_turns_each_carry_their_own_turn_id(
    client: httpx.AsyncClient,
    scripted_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two streamed turns in flight at once never see each other's id."""
    # The phone answers only once both turns have an invoke outstanding, so each
    # of the four invokes is sent while the other turn is mid-dispatch.
    phone = AnsweringPhone(batch=2)
    channel = await _wire_phone(monkeypatch, phone)
    turn_a, turn_b = "01JTURNAAAAAAAAAAAAAAAAAAA", "01JTURNBBBBBBBBBBBBBBBBBBB"
    try:
        first, second = await asyncio.wait_for(
            asyncio.gather(
                client.post(
                    "/v1/chat/completions",
                    json=_body("check turn a", stream=True),
                    headers={"X-Sotto-Turn-Id": turn_a},
                ),
                client.post(
                    "/v1/chat/completions",
                    json=_body("check turn b", stream=True),
                    headers={"X-Sotto-Turn-Id": turn_b},
                ),
            ),
            5.0,
        )
    finally:
        await channel.aclose()

    assert first.status_code == second.status_code == 200
    assert len(phone.invokes) == 4
    by_call = {i["invocation_id"]: i["turn_id"] for i in phone.invokes}
    assert by_call == {
        "call_a_0": turn_a,
        "call_a_1": turn_a,
        "call_b_0": turn_b,
        "call_b_1": turn_b,
    }
