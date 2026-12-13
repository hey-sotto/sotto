# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A retried completion turn is idempotent on the Mac (api.md 7.7, issue #445).

A client that sends ``X-Sotto-Turn-Id`` and retries the same turn must not store
its user message twice, count a second user turn, or run a tool a second time. A
client that sends no id behaves as before. These drive the real completion route on
both store backends with a scripted model and a fake dispatcher, so no model, phone
or network is involved.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from orchestrator import main
from orchestrator.audit import InMemoryAuditLog
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelRequest, ToolCall, ToolResult, ToolSpec
from orchestrator.store import ChatStore, Message, TurnToolCall

pytestmark = pytest.mark.usefixtures("isolated_memory_store")

_TURN = "01JTESTTURN0000000000000AB"
_OTHER_TURN = "01JTESTTURN0000000000000CD"


class FakeDispatcher:
    """A tool dispatcher that counts calls and answers with a fixed battery level."""

    def __init__(self, *, delay: float = 0.0, on_dispatch: Any = None) -> None:
        self.calls: list[str] = []
        self.confirmations: list[bool] = []
        self._delay = delay
        self._on_dispatch = on_dispatch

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
        self.confirmations.append(requires_confirmation)
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._on_dispatch is not None:
            self._on_dispatch()
        if requires_confirmation:
            return ToolResult(status="ok", output={"sent": True}, decision="approved")
        return ToolResult(status="ok", output={"level": 80})


@pytest.fixture
def dispatcher(isolated_store: ChatStore, monkeypatch: pytest.MonkeyPatch) -> FakeDispatcher:
    """Wire a fake dispatcher with get_battery switched on globally."""
    isolated_store.set_tool_policy("get_battery", "global", None, True)
    fake = FakeDispatcher()
    monkeypatch.setattr(main, "_tool_dispatcher", fake)
    monkeypatch.setattr(main, "_audit_log", None)
    return fake


def _battery_then_answer(request: ModelRequest) -> ScriptedStep:
    """Call get_battery once, then answer with the level the tool message carried."""
    tool_messages = [m for m in request.messages if m.role == "tool"]
    if tool_messages:
        return ScriptedStep(text=f"Battery says {tool_messages[-1].content}")
    if request.tools:
        return ScriptedStep(
            tool_calls=[ToolCall(id="call_0", name="get_battery", arguments={})],
            finish_reason="tool_calls",
        )
    return ScriptedStep(text="Battery check.")


def _send_sms_then_answer(request: ModelRequest) -> ScriptedStep:
    """Call the high-risk send_sms once, then answer with what the tool message said."""
    tool_messages = [m for m in request.messages if m.role == "tool"]
    if tool_messages:
        return ScriptedStep(text=f"SMS says {tool_messages[-1].content}")
    if request.tools:
        call = ToolCall(
            id="call_0", name="send_sms", arguments={"to": "+15551234567", "body": "hi"}
        )
        return ScriptedStep(tool_calls=[call], finish_reason="tool_calls")
    return ScriptedStep(text="Texting.")


@pytest.fixture
def model() -> Iterator[ScriptedModelClient]:
    """A model that answers every call with a short reply."""
    client = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text="Done."))
    app.dependency_overrides[get_model_client] = lambda: client
    yield client
    app.dependency_overrides.pop(get_model_client, None)


@pytest.fixture
def tool_model() -> Iterator[ScriptedModelClient]:
    """A model that calls get_battery once, then answers."""
    client = ScriptedModelClient(matcher=_battery_then_answer)
    app.dependency_overrides[get_model_client] = lambda: client
    yield client
    app.dependency_overrides.pop(get_model_client, None)


def _turn_calls(client: ScriptedModelClient) -> int:
    """Count the model calls that were not the title call."""
    return sum(1 for r in client.calls if not _is_title(r))


def _is_title(request: ModelRequest) -> bool:
    from orchestrator.chat_titles import is_title_request

    return is_title_request(request)


async def _post(
    client: httpx.AsyncClient,
    *,
    turn_id: str | None,
    chat_id: str | None = None,
    stream: bool = False,
    store: bool | None = None,
    text: str = "how is the battery",
) -> httpx.Response:
    headers: dict[str, str] = {}
    if turn_id is not None:
        headers["X-Sotto-Turn-Id"] = turn_id
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    body: dict[str, Any] = {
        "model": "sotto",
        "stream": stream,
        "messages": [{"role": "user", "content": text}],
    }
    if store is not None:
        body["store"] = store
    return await client.post("/v1/chat/completions", json=body, headers=headers)


def _roles(store: ChatStore, chat_id: str) -> list[str]:
    return [m.role for m in store.list_messages(chat_id, limit=100).items]


def _sse_text(body: str) -> str:
    """Join the content deltas of an SSE body."""
    out: list[str] = []
    for line in body.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            payload = json.loads(line[len("data: ") :])
            for choice in payload.get("choices", []):
                out.append(choice.get("delta", {}).get("content") or "")
    return "".join(out)


# --- the route --------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_same_turn_id_twice_stores_one_user_message(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: ScriptedModelClient,
    stream: bool,
) -> None:
    """A retry with the same id stores one user message and counts one user turn."""
    first = await _post(client, turn_id=_TURN, stream=stream)
    chat_id = first.headers["x-sotto-chat-id"]
    # The first turn died before its reply was stored: drop the assistant message.
    await _post(client, turn_id=_TURN, chat_id=chat_id, stream=stream)

    assert _roles(isolated_store, chat_id).count("user") == 1
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert chat.user_turns == 1


async def test_same_turn_id_in_another_chat_stores_both(
    client: httpx.AsyncClient, isolated_store: ChatStore, model: ScriptedModelClient
) -> None:
    first = await _post(client, turn_id=_TURN)
    second = await _post(client, turn_id=_TURN)

    chat_a = first.headers["x-sotto-chat-id"]
    chat_b = second.headers["x-sotto-chat-id"]
    assert chat_a != chat_b
    assert _roles(isolated_store, chat_a).count("user") == 1
    assert _roles(isolated_store, chat_b).count("user") == 1


async def test_no_turn_id_keeps_todays_behavior(
    client: httpx.AsyncClient, isolated_store: ChatStore, model: ScriptedModelClient
) -> None:
    first = await _post(client, turn_id=None)
    chat_id = first.headers["x-sotto-chat-id"]
    await _post(client, turn_id=None, chat_id=chat_id)

    assert _roles(isolated_store, chat_id).count("user") == 2
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert chat.user_turns == 2
    assert _turn_calls(model) == 2


async def test_store_false_stores_nothing_and_is_not_deduplicated(
    client: httpx.AsyncClient, isolated_store: ChatStore, model: ScriptedModelClient
) -> None:
    await _post(client, turn_id=_TURN, store=False)
    await _post(client, turn_id=_TURN, store=False)

    assert _turn_calls(model) == 2
    assert isolated_store.list_chats(limit=100, hidden="any").items == []


@pytest.mark.parametrize("stream", [False, True])
async def test_replay_returns_stored_reply_without_the_model(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: ScriptedModelClient,
    stream: bool,
) -> None:
    """A completed turn retried with its id streams the stored text, no model call."""
    first = await _post(client, turn_id=_TURN, stream=stream)
    chat_id = first.headers["x-sotto-chat-id"]
    calls_before = len(model.calls)

    replay = await _post(client, turn_id=_TURN, chat_id=chat_id, stream=stream)

    assert replay.status_code == 200
    assert len(model.calls) == calls_before
    if stream:
        assert _sse_text(replay.text) == "Done."
        assert replay.text.rstrip().endswith("data: [DONE]")
    else:
        assert replay.json()["choices"][0]["message"]["content"] == "Done."
    assert _roles(isolated_store, chat_id) == ["user", "assistant"]


async def test_rerun_after_a_failed_turn_stores_one_reply(
    client: httpx.AsyncClient, isolated_store: ChatStore, model: ScriptedModelClient
) -> None:
    """A keyed user message with no reply behind it reruns the model once."""
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="how is the battery", turn_id=_TURN)
    )

    response = await _post(client, turn_id=_TURN, chat_id=chat.id)

    assert response.status_code == 200
    assert _turn_calls(model) == 1
    assert _roles(isolated_store, chat.id) == ["user", "assistant"]


async def test_rerun_reuses_a_stored_tool_result(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
) -> None:
    """A tool that ran under the turn is not dispatched again; the model sees its result."""
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="how is the battery", turn_id=_TURN)
    )
    isolated_store.put_turn_tool_call(
        chat.id,
        _TURN,
        0,
        TurnToolCall(
            tool_name="get_battery", arguments={}, status="ok", output={"level": 42}, error=None
        ),
    )

    response = await _post(client, turn_id=_TURN, chat_id=chat.id)

    assert response.status_code == 200
    assert dispatcher.calls == []
    tool_messages = [m for r in tool_model.calls for m in r.messages if m.role == "tool"]
    assert tool_messages and '"level": 42' in (tool_messages[0].content or "")
    assert "42" in response.json()["choices"][0]["message"]["content"]


async def test_rerun_with_recorded_tool_calls_streams_each_call_done_once_and_never_redispatches(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
) -> None:
    """A rerun shows a recorded call as one settled item, with no running state."""
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="how is the battery", turn_id=_TURN)
    )
    isolated_store.put_turn_tool_call(
        chat.id,
        _TURN,
        0,
        TurnToolCall(
            tool_name="get_battery", arguments={}, status="ok", output={"level": 42}, error=None
        ),
    )

    response = await _post(client, turn_id=_TURN, chat_id=chat.id, stream=True)

    assert dispatcher.calls == []
    items = [
        json.loads(line[len("data: ") :])["item"]
        for line in response.text.splitlines()
        if line.startswith("data: ") and '"sotto.activity"' in line
    ]
    assert [(i["id"], i["state"]) for i in items] == [("tool_0_0", "done")]


async def test_tool_without_a_stored_result_runs_and_is_recorded(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
) -> None:
    first = await _post(client, turn_id=_TURN)

    assert dispatcher.calls == ["get_battery"]
    chat_id = first.headers["x-sotto-chat-id"]
    recorded = isolated_store.get_turn_tool_call(chat_id, _TURN, 0)
    assert recorded is not None
    assert (recorded.tool_name, recorded.status, recorded.output) == (
        "get_battery",
        "ok",
        {"level": 80},
    )


async def test_stored_result_for_a_different_call_is_not_reused_or_overwritten(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
) -> None:
    """A rerun whose call differs from the one recorded runs, and keeps the old record."""
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="how is the battery", turn_id=_TURN)
    )
    timer = TurnToolCall(
        tool_name="set_timer", arguments={"duration_seconds": 5}, status="ok", output={}, error=None
    )
    isolated_store.put_turn_tool_call(chat.id, _TURN, 0, timer)

    await _post(client, turn_id=_TURN, chat_id=chat.id)

    assert dispatcher.calls == ["get_battery"]
    assert isolated_store.get_turn_tool_call(chat.id, _TURN, 0) == timer
    recorded = isolated_store.list_turn_tool_calls(chat.id, _TURN)
    assert [r.tool_name for _, r in sorted(recorded.items())] == ["set_timer", "get_battery"]


async def test_a_reordered_rerun_reuses_each_call_by_content(
    isolated_store: ChatStore,
) -> None:
    """A call recorded at another index still matches, and no call is consumed twice."""
    chat = isolated_store.create_chat(main.default_project().id)
    ledger = main._StoreToolLedger(chat.id, _TURN)
    first = ToolCall(id="a", name="get_battery", arguments={})
    second = ToolCall(id="b", name="set_timer", arguments={"duration_seconds": 5})
    ledger.record(0, first, ToolResult(status="ok", output={"level": 1}))
    ledger.record(1, second, ToolResult(status="ok", output={}))

    rerun = main._StoreToolLedger(chat.id, _TURN)
    assert rerun.recall(0, second) is not None
    assert rerun.recall(1, first) is not None
    assert rerun.recall(2, first) is None, "a recorded call is reused once per run"


async def test_denied_result_is_reused_and_the_model_sees_the_denial(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
) -> None:
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="how is the battery", turn_id=_TURN)
    )
    isolated_store.put_turn_tool_call(
        chat.id,
        _TURN,
        0,
        TurnToolCall(
            tool_name="get_battery",
            arguments={},
            status="denied",
            output=None,
            error={"code": "denied", "message": "owner said no"},
            decision="denied",
        ),
    )

    response = await _post(client, turn_id=_TURN, chat_id=chat.id)

    assert response.status_code == 200
    assert dispatcher.calls == []
    tool_messages = [m for r in tool_model.calls for m in r.messages if m.role == "tool"]
    assert tool_messages and "denied" in (tool_messages[0].content or "")
    assert "owner said no" in (tool_messages[0].content or "")


async def test_high_risk_call_without_a_record_asks_for_confirmation_again(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    dispatcher: FakeDispatcher,
) -> None:
    """A rerun of a call with no recorded result is dispatched with confirmation required."""
    isolated_store.set_tool_policy("send_sms", "global", None, True)
    model = ScriptedModelClient(matcher=_send_sms_then_answer)
    app.dependency_overrides[get_model_client] = lambda: model
    try:
        chat = isolated_store.create_chat(main.default_project().id)
        isolated_store.append_turn_message(
            chat.id, Message(role="user", content="text them", turn_id=_TURN)
        )

        response = await _post(client, turn_id=_TURN, chat_id=chat.id)
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    assert dispatcher.calls == ["send_sms"]
    assert dispatcher.confirmations == [True]
    recorded = isolated_store.get_turn_tool_call(chat.id, _TURN, 0)
    assert recorded is not None and recorded.decision == "approved"


async def test_failed_ledger_write_keeps_the_audit_row_and_the_turn(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool ran, so its audit row is written and the reply arrives, whatever the ledger does."""
    audit = InMemoryAuditLog()
    monkeypatch.setattr(main, "_audit_log", audit)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(isolated_store, "put_turn_tool_call", refuse)

    response = await _post(client, turn_id=_TURN, stream=True)

    assert response.status_code == 200
    assert response.text.rstrip().endswith("data: [DONE]")
    assert "Battery says" in _sse_text(response.text)
    assert dispatcher.calls == ["get_battery"]
    rows = audit.list_invocations(limit=10).items
    assert [(r.tool_name, r.status, r.reused) for r in rows] == [("get_battery", "ok", False)]


async def test_chat_deleted_during_the_tool_still_audits_the_executed_call(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chat deleted while a call awaits confirmation must not lose that call's audit row."""
    audit = InMemoryAuditLog()
    monkeypatch.setattr(main, "_audit_log", audit)
    isolated_store.set_tool_policy("get_battery", "global", None, True)
    chat = isolated_store.create_chat(main.default_project().id)
    deleting = FakeDispatcher(on_dispatch=lambda: isolated_store.delete_chat(chat.id))
    monkeypatch.setattr(main, "_tool_dispatcher", deleting)

    # Storing the reply in the deleted chat fails afterwards, as it did before this
    # change; what matters here is the audit row of the call that ran.
    with contextlib.suppress(KeyError):
        await _post(client, turn_id=_TURN, chat_id=chat.id)

    assert deleting.calls == ["get_battery"]
    rows = audit.list_invocations(limit=10).items
    assert [(r.tool_name, r.status, r.reused) for r in rows] == [("get_battery", "ok", False)]


async def test_replay_reports_the_stored_finish_reason(
    client: httpx.AsyncClient, isolated_store: ChatStore, model: ScriptedModelClient
) -> None:
    """A reply stored with finish reason ``length`` replays as ``length``, not ``stop``."""
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="go on", turn_id=_TURN, created_at=1.0)
    )
    isolated_store.append_message(
        chat.id,
        Message(role="assistant", content="cut short", created_at=2.0, finish_reason="length"),
    )

    buffered = await _post(client, turn_id=_TURN, chat_id=chat.id)
    streamed = await _post(client, turn_id=_TURN, chat_id=chat.id, stream=True)

    assert buffered.json()["choices"][0]["finish_reason"] == "length"
    finish = [
        json.loads(line[6:])["choices"][0].get("finish_reason")
        for line in streamed.text.splitlines()
        if line.startswith("data: {") and json.loads(line[6:]).get("choices")
    ]
    assert "length" in finish and "stop" not in finish
    assert model.calls == []


async def test_a_turn_stores_its_finish_reason_for_a_later_replay(
    client: httpx.AsyncClient, isolated_store: ChatStore, model: ScriptedModelClient
) -> None:
    first = await _post(client, turn_id=_TURN)
    chat_id = first.headers["x-sotto-chat-id"]

    reply = isolated_store.get_turn_reply(chat_id, _TURN)

    assert reply is not None and (reply.text, reply.finish_reason) == ("Done.", "stop")


async def test_reused_result_is_audited_as_reused_not_executed(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    dispatcher: FakeDispatcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The audit row for a reused result says so, so executions are not double counted."""
    audit = InMemoryAuditLog()
    monkeypatch.setattr(main, "_audit_log", audit)
    first = await _post(client, turn_id=_TURN)
    chat_id = first.headers["x-sotto-chat-id"]
    # Make the turn look failed: forget the stored reply by retrying on a fresh chat
    # row is not possible, so seed a second keyed turn with the recorded call.
    isolated_store.append_turn_message(
        chat_id, Message(role="user", content="again", turn_id=_OTHER_TURN)
    )
    record = isolated_store.get_turn_tool_call(chat_id, _TURN, 0)
    assert record is not None
    isolated_store.put_turn_tool_call(chat_id, _OTHER_TURN, 0, record)

    await _post(client, turn_id=_OTHER_TURN, chat_id=chat_id)

    rows = audit.list_invocations(limit=10).items
    reused = [r for r in rows if r.reused]
    ran = [r for r in rows if not r.reused]
    assert len(ran) == 1 and len(reused) == 1
    assert dispatcher.calls == ["get_battery"]


async def test_concurrent_requests_with_one_turn_id_store_and_run_once(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    tool_model: ScriptedModelClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two simultaneous requests with one id: one user message, one tool run, one reply."""
    isolated_store.set_tool_policy("get_battery", "global", None, True)
    slow = FakeDispatcher(delay=0.2)
    monkeypatch.setattr(main, "_tool_dispatcher", slow)
    monkeypatch.setattr(main, "_audit_log", None)
    chat = isolated_store.create_chat(main.default_project().id)

    first, second = await asyncio.gather(
        _post(client, turn_id=_TURN, chat_id=chat.id),
        _post(client, turn_id=_TURN, chat_id=chat.id),
    )

    assert first.status_code == 200 and second.status_code == 200
    assert slow.calls == ["get_battery"]
    assert _roles(isolated_store, chat.id) == ["user", "assistant"]
    assert (
        first.json()["choices"][0]["message"]["content"]
        == second.json()["choices"][0]["message"]["content"]
    )
