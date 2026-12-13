# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The agent loop yields tool activity items (agent-loop.md sections 8.1 and 8.2)."""

from __future__ import annotations

import asyncio
import gc
from collections.abc import Callable

import pytest

from orchestrator.activity import ActivityCollector
from orchestrator.agent import _Thinking, run_agent_turn, run_agent_turn_buffered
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


async def test_blocked_search_settles_failed_with_a_plain_summary() -> None:
    blocked = ToolResult(status="unavailable", error={"code": "search_blocked", "message": "m"})
    final = _items(await _run(_ctx([_spec("web_search")]), _two_steps(), _Dispatcher(blocked)))[-1]
    assert final.state == "failed"
    assert final.summary == "Search engines did not answer"
    assert final.detail is None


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


def _ctx_with(**kw: object) -> TurnContext:
    ctx = _ctx([_spec("web_search")])
    for key, value in kw.items():
        setattr(ctx, key, value)
    return ctx


class _OrderClient(ScriptedModelClient):
    """Records how many context items were yielded when each model call began."""

    def __init__(self, steps: list[ScriptedStep], seen: list[object]) -> None:
        super().__init__(steps)
        self.seen = seen
        self.at_call: list[int] = []

    async def stream(self, request):  # type: ignore[no-untyped-def]
        self.at_call.append(len([e for e in self.seen if isinstance(e, ActivityUpdate)]))
        async for event in super().stream(request):
            yield event


async def test_context_items_emit_before_the_first_model_call() -> None:
    ctx = _ctx_with(project_notes="## Project notes\n- a", memories=["likes tea"])
    seen: list[object] = []
    client = _OrderClient([ScriptedStep(text="Hi.")], seen)
    async for ev in run_agent_turn(ctx, client=client, model=_MODEL, dispatcher=_Dispatcher()):  # type: ignore[arg-type]
        seen.append(ev)
    assert client.at_call == [2]
    assert [i.id for i in _items(seen)] == ["ctx_notes", "ctx_memory"]


async def test_notes_item_detail_is_the_notes_text() -> None:
    notes = "## Project notes\n- the build is blue"
    events = await _run(
        _ctx_with(project_notes=notes),
        ScriptedModelClient([ScriptedStep(text="Hi.")]),
        _Dispatcher(),
    )
    (item,) = _items(events)
    assert (item.id, item.kind, item.label, item.detail) == (
        "ctx_notes",
        "context",
        "Used project notes",
        notes,
    )


async def test_memory_item_label_counts_memories_and_detail_lists_them() -> None:
    client = ScriptedModelClient([ScriptedStep(text="Hi.")])
    (two,) = _items(
        await _run(_ctx_with(memories=["likes tea", "has a dog"]), client, _Dispatcher())
    )
    assert two.label == "Recalled 2 memories" and two.detail == "likes tea\nhas a dog"
    client = ScriptedModelClient([ScriptedStep(text="Hi.")])
    (one,) = _items(await _run(_ctx_with(memories=["likes tea"]), client, _Dispatcher()))
    assert one.label == "Recalled 1 memory"
    assert "tea" not in one.label


async def test_no_context_items_when_notes_and_memories_empty() -> None:
    client = ScriptedModelClient([ScriptedStep(text="Hi.")])
    ctx = _ctx_with(project_notes="", memories=[])
    assert _items(await _run(ctx, client, _Dispatcher())) == []


async def test_context_item_is_sent_once_already_done() -> None:
    ctx = _ctx_with(memories=["a"])
    client = _two_steps()
    items = _items(await _run(ctx, client, _Dispatcher()))
    memory = [i for i in items if i.id == "ctx_memory"]
    assert len(memory) == 1 and memory[0].state == "done"
    assert memory[0].started_at is not None and memory[0].ended_at is not None


async def test_think_flag_reaches_every_model_round() -> None:
    client = _two_steps()
    await _run(_ctx_with(think=True), client, _Dispatcher())
    assert [r.think for r in client.calls] == [True, True]
    client = _two_steps()
    await _run(_ctx_with(), client, _Dispatcher())
    assert [r.think for r in client.calls] == [False, False]


def _think_items(events: list[object]) -> list:
    return [i for i in _items(events) if i.kind == "thinking"]


async def test_thinking_item_runs_then_settles_when_text_begins() -> None:
    client = ScriptedModelClient([ScriptedStep(thinking="hmm", text="Hi.")])
    ticks = iter([100.0, 106.0])
    events = await _run(_ctx_with(think=True), client, _Dispatcher(), clock=ticks.__next__)
    running, done = _think_items(events)
    assert (running.id, running.state, running.label) == ("think_0", "running", "Thinking...")
    assert (done.id, done.state, done.label) == ("think_0", "done", "Thought for 6s")
    assert done.detail == "hmm"
    texts = [e.text for e in events if isinstance(e, AssistantTextDelta)]
    assert "".join(texts) == "Hi."


async def test_thinking_item_settles_when_a_tool_call_begins_the_output() -> None:
    client = ScriptedModelClient(
        [
            ScriptedStep(thinking="plan", tool_calls=[_call()], finish_reason="tool_calls"),
            ScriptedStep(text="Done."),
        ]
    )
    events = await _run(_ctx_with(think=True), client, _Dispatcher())
    states = [(i.id, i.state) for i in _think_items(events)]
    assert states == [("think_0", "running"), ("think_0", "done")]
    first_done = next(
        n
        for n, e in enumerate(events)
        if isinstance(e, ActivityUpdate) and e.item.id == "think_0" and e.item.state == "done"
    )
    first_tool = next(
        n for n, e in enumerate(events) if isinstance(e, ActivityUpdate) and e.item.kind == "tool"
    )
    assert first_done < first_tool


async def test_thinking_item_settles_on_completed_when_no_output() -> None:
    client = ScriptedModelClient([ScriptedStep(thinking="only thoughts")])
    events = await _run(_ctx_with(think=True), client, _Dispatcher())
    assert [i.state for i in _think_items(events)] == ["running", "done"]


async def test_each_round_gets_its_own_thinking_item() -> None:
    client = ScriptedModelClient(
        [
            ScriptedStep(thinking="one", tool_calls=[_call()], finish_reason="tool_calls"),
            ScriptedStep(thinking="two", text="Done."),
        ]
    )
    events = await _run(_ctx_with(think=True), client, _Dispatcher())
    done = [i for i in _think_items(events) if i.state == "done"]
    assert [(i.id, i.detail) for i in done] == [("think_0", "one"), ("think_1", "two")]


async def test_5000_char_reasoning_detail_is_4000_chars() -> None:
    client = ScriptedModelClient([ScriptedStep(thinking="x" * 5000, text="Hi.", chunk_size=500)])
    events = await _run(_ctx_with(think=True), client, _Dispatcher())
    done = next(i for i in _think_items(events) if i.state == "done")
    assert len(done.detail) == 4000


async def test_no_thinking_item_when_the_model_returns_no_reasoning() -> None:
    client = ScriptedModelClient([ScriptedStep(text="Hi.")])
    events = await _run(_ctx_with(think=True), client, _Dispatcher())
    assert _think_items(events) == []


async def test_reasoning_never_enters_reply_text() -> None:
    client = ScriptedModelClient([ScriptedStep(thinking="secret plan", text="Answer.")])
    events = await _run(_ctx_with(think=True), client, _Dispatcher())
    text = "".join(e.text for e in events if isinstance(e, AssistantTextDelta))
    assert text == "Answer."


def _clock(*times: float) -> Callable[[], float]:
    readings = iter(times)
    return lambda: next(readings)


def test_settled_thinking_ignores_later_deltas() -> None:
    thinking = _Thinking(0, _clock(100.0, 106.0))
    running = thinking.delta("plan")
    done = thinking.settle()
    assert running is not None
    assert (running.item.id, running.item.state) == ("think_0", "running")
    assert done is not None
    assert (done.item.id, done.item.state, done.item.label) == ("think_0", "done", "Thought for 6s")
    assert thinking.delta("late fragment") is None
    assert thinking.settle() is None


def test_elapsed_seconds_floor_the_clock_difference() -> None:
    for ended, label in [(106.5, "Thought for 6s"), (107.9, "Thought for 7s")]:
        thinking = _Thinking(0, _clock(100.0, ended))
        thinking.delta("x")
        done = thinking.settle()
        assert done is not None
        assert done.item.label == label


async def test_buffered_turn_forwards_its_clock_and_returns_settled_activity() -> None:
    collector = ActivityCollector()

    turn = await run_agent_turn_buffered(
        _ctx([_spec("web_search")]),
        client=_two_steps(),
        model=_MODEL,
        dispatcher=_Dispatcher(),  # type: ignore[arg-type]
        collector=collector,
        clock=lambda: 1234.0,
    )

    assert turn.text == "Done."
    (item,) = [i for i in turn.activity if i.kind == "tool"]
    assert item.state == "done"
    assert item.started_at == 1234.0 and item.ended_at == 1234.0
