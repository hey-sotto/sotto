# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A streamed turn stores, replays and settles its activity list.

These drive the real completion route with a scripted model and a fake dispatcher.
No stored or replayed item is ever ``running``: a turn that ends without a reply
stores nothing, and one that completes stores its settled items.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from orchestrator import main
from orchestrator.activity import ActivityCollector
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ActivityItem, ModelRequest, ToolCall, ToolResult, ToolSpec
from orchestrator.store import ChatStore, Message, TurnReply

pytestmark = pytest.mark.usefixtures("isolated_memory_store")

_TURN = "01JTESTTURN0000000000000AB"
_MODEL = "test-model:1b"


class _Dispatcher:
    """A dispatcher that answers at once, or waits on a gate when one is given."""

    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.started = asyncio.Event()
        self.calls: list[str] = []
        self._gate = gate

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        self.calls.append(call.name)
        self.started.set()
        if self._gate is not None:
            await self._gate.wait()
        return ToolResult(status="ok", output={"level": 80})


def _battery_then(
    answer: ScriptedStep, *, thinking: str = ""
) -> Callable[[ModelRequest], ScriptedStep]:
    def matcher(request: ModelRequest) -> ScriptedStep:
        if any(m.role == "tool" for m in request.messages):
            return answer
        if request.tools:
            return ScriptedStep(
                thinking=thinking,
                tool_calls=[ToolCall(id="call_0", name="get_battery", arguments={})],
                finish_reason="tool_calls",
            )
        return ScriptedStep(text="Battery check.")

    return matcher


@pytest.fixture
def wire(isolated_store: ChatStore, monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Dispatcher]:
    """Install a model script and a dispatcher; return the dispatcher."""
    monkeypatch.setattr(main, "selected_model", lambda: _MODEL)
    monkeypatch.setattr(main, "_audit_log", None)
    isolated_store.set_tool_policy("get_battery", "global", None, True)

    def install(
        matcher: Callable[[ModelRequest], ScriptedStep], gate: asyncio.Event | None = None
    ) -> _Dispatcher:
        dispatcher = _Dispatcher(gate)
        monkeypatch.setattr(main, "_tool_dispatcher", dispatcher)
        model = ScriptedModelClient(matcher=matcher)
        app.dependency_overrides[get_model_client] = lambda: model
        return dispatcher

    yield install
    app.dependency_overrides.pop(get_model_client, None)


def _events(body: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[len("data: ") :])
        for line in body.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def _streamed_items(body: str) -> list[dict[str, Any]]:
    return [e["item"] for e in _events(body) if e.get("object") == "sotto.activity"]


def _text(body: str) -> str:
    return "".join(
        c.get("delta", {}).get("content") or "" for e in _events(body) for c in e.get("choices", [])
    )


async def _post(
    client: httpx.AsyncClient,
    *,
    chat_id: str | None = None,
    turn_id: str | None = _TURN,
    think: bool = False,
) -> httpx.Response:
    headers: dict[str, str] = {}
    if turn_id is not None:
        headers["X-Sotto-Turn-Id"] = turn_id
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    if think:
        headers["X-Sotto-Think"] = "1"
    body = {"model": "sotto", "stream": True, "messages": [{"role": "user", "content": "battery?"}]}
    return await client.post("/v1/chat/completions", json=body, headers=headers)


def _assistant(store: ChatStore, chat_id: str) -> list[Message]:
    return [m for m in store.list_messages(chat_id, limit=100).items if m.role == "assistant"]


async def test_streamed_turn_stores_settled_items_with_served_last(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(text="It is at 80.")))

    response = await _post(client)

    chat_id = response.headers["x-sotto-chat-id"]
    (reply,) = _assistant(isolated_store, chat_id)
    assert reply.activity is not None
    assert [i["id"] for i in reply.activity] == ["tool_0_0", "served"]
    assert all(i["state"] != "running" for i in reply.activity)
    assert reply.activity[-1]["kind"] == "served"
    assert reply.activity[-1]["label"] == "Answered by test-model:1b on your Mac"


async def test_streamed_activity_ids_match_stored_ids(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(text="It is at 80.")))

    response = await _post(client)

    (reply,) = _assistant(isolated_store, response.headers["x-sotto-chat-id"])
    assert reply.activity is not None
    streamed = {i["id"] for i in _streamed_items(response.text)}
    stored = {i["id"] for i in reply.activity if i["kind"] != "served"}
    assert streamed == stored == {"tool_0_0"}


async def test_failed_stream_never_stores_a_running_item(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(finish_reason="error")))

    response = await _post(client)

    chat_id = response.headers["x-sotto-chat-id"]
    assert "model_backend_unavailable" in response.text
    for message in isolated_store.list_messages(chat_id, limit=100).items:
        assert all(i["state"] != "running" for i in message.activity or [])
    assert _assistant(isolated_store, chat_id) == []


def test_unsettled_collector_is_stored_as_interrupted() -> None:
    collector = ActivityCollector()
    collector.add(
        ActivityItem(id="tool_0_0", kind="tool", state="running", label="Reading", tool="t")
    )

    stored = main._turn_activity(collector, _MODEL)

    assert [(i["id"], i["state"], i["summary"]) for i in stored] == [
        ("tool_0_0", "failed", "Interrupted"),
        ("served", "done", None),
    ]


async def test_client_disconnect_mid_tool_stores_no_assistant_message(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    """A client that drops mid-tool stores no assistant message.

    The running-to-failed conversion is pinned by
    test_unsettled_collector_is_stored_as_interrupted.
    """
    dispatcher = wire(_battery_then(ScriptedStep(text="It is at 80.")), gate=asyncio.Event())
    chat = isolated_store.create_chat(main.default_project().id)

    task = asyncio.create_task(_post(client, chat_id=chat.id))
    await asyncio.wait_for(dispatcher.started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _assistant(isolated_store, chat.id) == []


async def test_replay_of_stored_reply_emits_stored_items_before_content_without_served(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    dispatcher = wire(_battery_then(ScriptedStep(text="It is at 80.")))
    first = await _post(client)
    chat_id = first.headers["x-sotto-chat-id"]

    replay = await _post(client, chat_id=chat_id)

    assert dispatcher.calls == ["get_battery"]
    assert _text(replay.text) == "It is at 80."
    items = _streamed_items(replay.text)
    assert [i["id"] for i in items] == ["tool_0_0"]
    assert all(i["state"] != "running" for i in items)
    order = [
        "activity" if e.get("object") == "sotto.activity" else "content"
        for e in _events(replay.text)
        if e.get("object") == "sotto.activity"
        or any(c.get("delta", {}).get("content") for c in e.get("choices", []))
    ]
    assert order == ["activity", "content"]


async def test_replay_does_not_duplicate_ids_the_phone_already_saw(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(text="It is at 80.")))
    first = await _post(client)
    chat_id = first.headers["x-sotto-chat-id"]

    replay = await _post(client, chat_id=chat_id)

    ids = [i["id"] for i in _streamed_items(replay.text)]
    assert len(ids) == len(set(ids))


async def test_thinking_reasoning_is_not_stored_in_message_content(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(text="It is at 80."), thinking="private musings"))

    response = await _post(client, think=True)

    (reply,) = _assistant(isolated_store, response.headers["x-sotto-chat-id"])
    assert reply.content == "It is at 80."
    assert reply.activity is not None
    thinking = [i for i in reply.activity if i["kind"] == "thinking"]
    assert len(thinking) == 1
    assert thinking[0]["detail"] == "private musings"
    assert all(i["state"] != "running" for i in reply.activity)


async def _post_buffered(
    client: httpx.AsyncClient, *, chat_id: str | None = None
) -> httpx.Response:
    headers = {"X-Sotto-Turn-Id": _TURN}
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    body = {"model": "sotto", "messages": [{"role": "user", "content": "battery?"}]}
    return await client.post("/v1/chat/completions", json=body, headers=headers)


async def test_nonstreamed_turn_returns_sotto_activity_array(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(text="It is at 80.")))

    response = await _post_buffered(client)

    body = response.json()
    assert body["choices"][0]["message"]["content"] == "It is at 80."
    items = body["sotto_activity"]
    assert [i["id"] for i in items] == ["tool_0_0", "served"]
    assert [i["state"] for i in items] == ["done", "done"]
    assert items[-1]["kind"] == "served"
    assert items[-1]["label"] == "Answered by test-model:1b on your Mac"
    (reply,) = _assistant(isolated_store, body["chat_id"])
    assert [i["id"] for i in reply.activity or []] == ["tool_0_0", "served"]


async def test_nonstreamed_served_item_is_stamped_by_the_turn_clock(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    wire: Callable[..., _Dispatcher],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed = 1_800_000_000.0
    monkeypatch.setattr(main, "_wall_clock", lambda: fixed)
    wire(_battery_then(ScriptedStep(text="It is at 80.")))

    response = await _post_buffered(client)

    served = response.json()["sotto_activity"][-1]
    assert served["id"] == "served"
    assert served["started_at"] == fixed
    assert served["ended_at"] == fixed


async def test_nonstreamed_turn_without_activity_omits_field(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    wire(_battery_then(ScriptedStep(text="It is at 80.")))
    first = await _post_buffered(client)
    chat_id = first.json()["chat_id"]
    monkey = pytest.MonkeyPatch()
    monkey.setattr(
        isolated_store, "get_turn_reply", lambda *_a: TurnReply("It is at 80.", "stop", None)
    )
    try:
        replay = await _post_buffered(client, chat_id=chat_id)
    finally:
        monkey.undo()

    assert replay.status_code == 200
    assert replay.json()["choices"][0]["message"]["content"] == "It is at 80."
    assert "sotto_activity" not in replay.json()


async def test_nonstreamed_replay_returns_stored_sotto_activity(
    client: httpx.AsyncClient, isolated_store: ChatStore, wire: Callable[..., _Dispatcher]
) -> None:
    dispatcher = wire(_battery_then(ScriptedStep(text="It is at 80.")))
    first = await _post_buffered(client)
    chat_id = first.json()["chat_id"]

    replay = await _post_buffered(client, chat_id=chat_id)

    assert dispatcher.calls == ["get_battery"]
    assert replay.json()["sotto_activity"] == first.json()["sotto_activity"]
    assert replay.json()["sotto_activity"][-1]["id"] == "served"
