# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A template reply and an idempotent turn must agree (api.md 7.7, fast-path design 3).

A template turn records its tool call and finish reason like a model reply, a replay
returns the stored text without the model, and a rerun that reuses a stored result
stores one reply and never runs the tool again.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import httpx
import pytest

from orchestrator import main
from orchestrator.audit import InMemoryAuditLog
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelRequest, ToolCall, ToolResult, ToolSpec
from orchestrator.store import ChatStore, Message, TurnToolCall

pytestmark = pytest.mark.usefixtures("isolated_memory_store")

_TURN = "01JTESTTURN0000000000000EF"
_REPLY = "Battery is at 64 percent."
_OUTPUT = {"level_percent": 64, "charging": False}


class _Dispatcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        self.calls.append(call.name)
        return ToolResult(status="ok", output=dict(_OUTPUT))


def _battery_step(request: ModelRequest) -> ScriptedStep:
    if any(m.role == "tool" for m in request.messages):
        return ScriptedStep(text="MODEL SECOND PASS")
    if request.tools:
        return ScriptedStep(
            tool_calls=[ToolCall(id="call_0", name="get_battery", arguments={})],
            finish_reason="tool_calls",
        )
    return ScriptedStep(text="Battery check.")


@pytest.fixture
def model() -> Iterator[ScriptedModelClient]:
    client = ScriptedModelClient(matcher=_battery_step)
    app.dependency_overrides[get_model_client] = lambda: client
    yield client
    app.dependency_overrides.pop(get_model_client, None)


@pytest.fixture
def dispatcher(isolated_store: ChatStore, monkeypatch: pytest.MonkeyPatch) -> _Dispatcher:
    isolated_store.set_tool_policy("get_battery", "global", None, True)
    fake = _Dispatcher()
    monkeypatch.setattr(main, "_tool_dispatcher", fake)
    monkeypatch.setattr(main, "_audit_log", None)
    return fake


def _model_passes(client: ScriptedModelClient) -> int:
    from orchestrator.chat_titles import is_title_request

    return sum(1 for r in client.calls if not is_title_request(r))


async def _post(
    client: httpx.AsyncClient, *, chat_id: str | None = None, stream: bool = False
) -> httpx.Response:
    headers = {"X-Sotto-Turn-Id": _TURN}
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    body = {
        "model": "sotto",
        "stream": stream,
        "messages": [{"role": "user", "content": "how is the battery"}],
    }
    return await client.post("/v1/chat/completions", json=body, headers=headers)


async def test_template_turn_stores_its_ledger_row_and_finish_reason(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: ScriptedModelClient,
    dispatcher: _Dispatcher,
) -> None:
    response = await _post(client)

    chat_id = response.headers["x-sotto-chat-id"]
    assert response.json()["choices"][0]["message"]["content"] == _REPLY
    assert _model_passes(model) == 1
    record = isolated_store.get_turn_tool_call(chat_id, _TURN, 0)
    assert record is not None and (record.tool_name, record.status) == ("get_battery", "ok")
    reply = isolated_store.get_turn_reply(chat_id, _TURN)
    assert reply is not None and (reply.text, reply.finish_reason) == (_REPLY, "stop")


async def test_replaying_a_template_turn_returns_the_stored_reply_once(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: ScriptedModelClient,
    dispatcher: _Dispatcher,
) -> None:
    first = await _post(client)
    chat_id = first.headers["x-sotto-chat-id"]

    again = await _post(client, chat_id=chat_id, stream=True)

    assert _REPLY in again.text and "MODEL SECOND PASS" not in again.text
    assert _model_passes(model) == 1
    assert dispatcher.calls == ["get_battery"]
    roles = [m.role for m in isolated_store.list_messages(chat_id, limit=100).items]
    assert roles == ["user", "assistant"]


async def test_rerun_with_a_stored_result_and_no_reply_stores_one_reply_and_reuses_it(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: ScriptedModelClient,
    dispatcher: _Dispatcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn that died before storing its reply reruns without running the tool again."""
    audit = InMemoryAuditLog()
    monkeypatch.setattr(main, "_audit_log", audit)
    chat = isolated_store.create_chat(main.default_project().id)
    isolated_store.append_turn_message(
        chat.id, Message(role="user", content="how is the battery", turn_id=_TURN)
    )
    isolated_store.put_turn_tool_call(
        chat.id,
        _TURN,
        0,
        TurnToolCall(
            tool_name="get_battery", arguments={}, status="ok", output=dict(_OUTPUT), error=None
        ),
    )

    response = await _post(client, chat_id=chat.id)

    assert response.json()["choices"][0]["message"]["content"] == _REPLY
    assert dispatcher.calls == []
    assert [r.reused for r in audit.list_invocations(limit=10).items] == [True]
    reply = isolated_store.get_turn_reply(chat.id, _TURN)
    assert reply is not None and (reply.text, reply.finish_reason) == (_REPLY, "stop")
    roles = [m.role for m in isolated_store.list_messages(chat.id, limit=100).items]
    assert roles == ["user", "assistant"]
