# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The agent loop yields tool activity items (agent-loop.md sections 8.1 and 8.2)."""

from __future__ import annotations

import asyncio
import gc
from collections.abc import Callable

import pytest

from orchestrator.agent import run_agent_turn
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    ActivityUpdate,
    AssistantTextDelta,
    ModelMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnContext,
)

_MODEL = "test-model:1b"


def _spec(name: str, *, executor: str = "server", risk: str = "low") -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"{name} tool",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}, "on": {"type": "boolean"}},
            "additionalProperties": False,
        },
        executor=executor,  # type: ignore[arg-type]
        risk=risk,  # type: ignore[arg-type]
    )


def _ctx(enabled: list[ToolSpec], user: str = "look it up") -> TurnContext:
    return TurnContext(
        chat_id="chat-1",
        project_id=None,
        history=[ModelMessage(role="user", content=user)],
        enabled_tools=enabled,
        disabled_tools=[],
    )


def _call(name: str = "web_search", id: str = "c1", **args: object) -> ToolCall:
    return ToolCall(id=id, name=name, arguments=dict(args) or {"query": "rust"})


class _Dispatcher:
    def __init__(self, result: ToolResult | None = None) -> None:
        self.result = result or ToolResult(status="ok", output={"results": []})
        self.calls = 0
        self.release = asyncio.Event()
        self.block = False
        self.wait_cb = False
        self.started = asyncio.Event()

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        self.calls += 1
        self.started.set()
        if self.wait_cb and on_confirm_wait is not None:
            on_confirm_wait()
        if self.block:
            await self.release.wait()
        return self.result


class _Ledger:
    def __init__(self, stored: dict[int, ToolResult]) -> None:
        self.stored = stored

    def recall(self, index: int, call: ToolCall) -> ToolResult | None:
        return self.stored.get(index)

    def record(self, index: int, call: ToolCall, result: ToolResult) -> None:
        self.stored[index] = result


def _two_steps(first: ScriptedStep | None = None) -> ScriptedModelClient:
    return ScriptedModelClient(
        [
            first or ScriptedStep(tool_calls=[_call()], finish_reason="tool_calls"),
            ScriptedStep(text="Done."),
        ]
    )


async def _run(ctx: TurnContext, client: object, dispatcher: object, **kw: object) -> list[object]:
    out: list[object] = []
    async for ev in run_agent_turn(
        ctx,
        client=client,  # type: ignore[arg-type]
        model=_MODEL,
        dispatcher=dispatcher,  # type: ignore[arg-type]
        **kw,  # type: ignore[arg-type]
    ):
        out.append(ev)
    return out


def _items(events: list[object]) -> list:
    return [e.item for e in events if isinstance(e, ActivityUpdate)]


async def test_tool_call_yields_running_then_done_with_same_id() -> None:
    clock = iter([100.0, 101.0, 102.0, 103.0]).__next__
    events = await _run(_ctx([_spec("web_search")]), _two_steps(), _Dispatcher(), clock=clock)
    items = _items(events)
    assert [(i.id, i.state) for i in items] == [("tool_0_0", "running"), ("tool_0_0", "done")]
    assert items[0].kind == "tool" and items[0].tool == "web_search"
    assert items[1].summary
    assert items[1].ended_at is not None and items[0].started_at is not None
    assert items[1].ended_at >= items[1].started_at


async def test_second_round_call_id_uses_round_and_global_index() -> None:
    client = ScriptedModelClient(
        [
            ScriptedStep(tool_calls=[_call(id="a")], finish_reason="tool_calls"),
            ScriptedStep(tool_calls=[_call(id="b")], finish_reason="tool_calls"),
            ScriptedStep(text="Done."),
        ]
    )
    events = await _run(_ctx([_spec("web_search")]), client, _Dispatcher())
    assert [i.id for i in _items(events)] == ["tool_0_0", "tool_0_0", "tool_1_1", "tool_1_1"]


async def test_activity_precedes_the_followup_text() -> None:
    events = await _run(_ctx([_spec("web_search")]), _two_steps(), _Dispatcher())
    texts = [n for n, e in enumerate(events) if isinstance(e, AssistantTextDelta)]
    acts = [n for n, e in enumerate(events) if isinstance(e, ActivityUpdate)]
    assert max(acts) < min(texts)


async def test_content_deltas_are_not_delayed_by_a_pending_dispatch() -> None:
    dispatcher = _Dispatcher()
    dispatcher.block = True
    client = _two_steps(
        ScriptedStep(text="Looking.", tool_calls=[_call()], finish_reason="tool_calls")
    )
    gen = run_agent_turn(
        _ctx([_spec("web_search")]),
        client=client,
        model=_MODEL,
        dispatcher=dispatcher,  # type: ignore[arg-type]
    )
    seen: list[object] = []
    async with asyncio.timeout(2):
        async for ev in gen:
            seen.append(ev)
            if isinstance(ev, ActivityUpdate) and ev.item.state == "running":
                break
    assert any(isinstance(e, AssistantTextDelta) for e in seen)
    assert not dispatcher.release.is_set()
    dispatcher.release.set()
    await gen.aclose()


async def test_confirmation_wait_shows_running_with_waiting_label() -> None:
    dispatcher = _Dispatcher(ToolResult(status="ok", output={}, decision="approved"))
    dispatcher.wait_cb = True
    dispatcher.block = True
    client = _two_steps(
        ScriptedStep(tool_calls=[_call("send_sms", to="x")], finish_reason="tool_calls")
    )
    spec = _spec("send_sms", executor="client", risk="high")
    spec.parameters["properties"]["to"] = {"type": "string"}
    gen = run_agent_turn(
        _ctx([spec]),
        client=client,
        model=_MODEL,
        dispatcher=dispatcher,  # type: ignore[arg-type]
    )
    labels: list[str] = []
    async with asyncio.timeout(2):
        async for ev in gen:
            if isinstance(ev, ActivityUpdate):
                labels.append(ev.item.label)
                if ev.item.label == "Waiting for your confirmation":
                    assert ev.item.state == "running" and ev.item.id == "tool_0_0"
                    assert not dispatcher.release.is_set()
                    dispatcher.release.set()
                    break
    rest = [ev async for ev in gen]
    final = _items(rest)[-1]
    assert final.id == "tool_0_0" and final.state == "done"
    assert "Waiting for your confirmation" in labels


async def test_declined_confirmation_settles_skipped_declined() -> None:
    dispatcher = _Dispatcher(ToolResult(status="denied", decision="denied"))
    client = _two_steps(
        ScriptedStep(tool_calls=[_call("send_sms", to="x")], finish_reason="tool_calls")
    )
    spec = _spec("send_sms", executor="client", risk="high")
    spec.parameters["properties"]["to"] = {"type": "string"}
    final = _items(await _run(_ctx([spec]), client, dispatcher))[-1]
    assert final.state == "skipped" and final.summary == "Declined"


async def test_error_result_settles_failed() -> None:
    dispatcher = _Dispatcher(ToolResult(status="error", error={"code": "x", "message": "boom"}))
    final = _items(await _run(_ctx([_spec("web_search")]), _two_steps(), dispatcher))[-1]
    assert final.state == "failed"


async def test_rerun_reusing_ledger_emits_done_once_never_running() -> None:
    dispatcher = _Dispatcher()
    ledger = _Ledger({0: ToolResult(status="ok", output={"results": []})})
    events = await _run(_ctx([_spec("web_search")]), _two_steps(), dispatcher, ledger=ledger)
    items = _items(events)
    assert [(i.id, i.state) for i in items] == [("tool_0_0", "done")]
    assert dispatcher.calls == 0


async def test_unknown_tool_and_invalid_arguments_yield_one_failed_item() -> None:
    client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[
                    _call("nope", id="a"),
                    ToolCall(id="b", name="web_search", arguments={"bogus": 1}),
                ],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Done."),
        ]
    )
    dispatcher = _Dispatcher()
    items = _items(await _run(_ctx([_spec("web_search")]), client, dispatcher))
    assert [(i.id, i.state) for i in items] == [("tool_0_0", "failed"), ("tool_0_1", "failed")]
    assert dispatcher.calls == 0


async def test_template_fast_reply_turn_emits_its_tool_item() -> None:
    call = ToolCall(id="c", name="get_battery", arguments={})
    client = ScriptedModelClient([ScriptedStep(tool_calls=[call], finish_reason="tool_calls")])
    spec = ToolSpec(
        name="get_battery",
        description="d",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        executor="client",
        risk="low",
    )
    dispatcher = _Dispatcher(
        ToolResult(status="ok", output={"level_percent": 64, "charging": False})
    )
    events = await _run(_ctx([spec], user="battery level"), client, dispatcher)
    assert any(isinstance(e, AssistantTextDelta) and e.text.startswith("Battery") for e in events)
    assert [(i.id, i.state) for i in _items(events)] == [
        ("tool_0_0", "running"),
        ("tool_0_0", "done"),
    ]


async def test_cancelling_the_consumer_cancels_the_pending_dispatch(
    recwarn: pytest.WarningsRecorder,
) -> None:
    dispatcher = _Dispatcher()
    dispatcher.block = True
    gen = run_agent_turn(
        _ctx([_spec("web_search")]),
        client=_two_steps(),
        model=_MODEL,
        dispatcher=dispatcher,  # type: ignore[arg-type]
    )
    first = await gen.__anext__()
    assert isinstance(first, ActivityUpdate) and first.item.state == "running"
    before = asyncio.all_tasks()
    consumer = asyncio.ensure_future(gen.__anext__())
    await asyncio.wait_for(dispatcher.started.wait(), 2)
    consumer.cancel()
    await asyncio.gather(consumer, return_exceptions=True)
    await gen.aclose()
    gc.collect()
    leaked = [t for t in asyncio.all_tasks() - before if not t.done()]
    assert leaked == []
    assert not [w for w in recwarn if "never retrieved" in str(w.message)]
