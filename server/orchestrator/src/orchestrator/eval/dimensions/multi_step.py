# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Multi-step / chained-reasoning dimension: drives the real agent loop (#379 4.2).

Unlike the pure B1-B4 scorers, this dimension runs the REAL buffered agent loop
(``run_agent_turn_buffered``) against a scripted model client and a scripted tool
dispatcher, then scores the collected turn. The loop is the source of truth for
tool dispatch, argument validation, and consent enforcement, so a passing draw
here means the production loop produced the scored behavior, not a re-implemented
copy of it.

One subtlety shapes the recorded-call semantics. The loop validates a tool call's
arguments against its closed schema BEFORE dispatch (``agent._dispatch_call`` ->
``_validate_arguments``), so an invalid model call never reaches the dispatcher.
For the ``self_corrected`` scorer to see both the invalid first attempt and the
valid retry, ``run_multi_step_task`` records the MODEL's emitted tool calls via a
thin recording proxy over the injected client, and returns those, not the
dispatcher's accepted subset.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from typing import Any

from ...agent import BufferedTurn, run_agent_turn_buffered
from ...model.router import ModelRouter
from ...model.testing import ScriptedModelClient, ScriptedStep
from ...model.types import (
    ModelClient,
    ModelEvent,
    ModelMessage,
    ModelRequest,
    ToolCall,
    ToolCallEmitted,
    ToolResult,
    ToolSpec,
    TurnContext,
)
from ...tools import _REGISTRY_BY_NAME, to_spec
from ..fidelity import REFERENCE_NOW
from ..scoring import arg_schema_error, contains_word, is_negated_window
from ..types import Draw, EvalTask

DIMENSION = "multi_step"

ScorerFn = Callable[..., Draw]


class ScriptedDispatcher:
    """A ToolDispatcher returning canned ToolResults, recording every call.

    Keyed by tool name. A name may map to a single ToolResult (returned every
    time) or to a list consumed in order (so a task can seed an error on the
    first call and an ok on the retry). Every dispatched call is appended to
    ``recorded`` as ``{"name": .., "arguments": {..}}``.
    """

    def __init__(self, results: dict[str, ToolResult | list[ToolResult]]) -> None:
        """Initialize the dispatcher.

        Arguments:
            results: Map of tool name to a single ToolResult or an ordered list
                consumed one per call (the last entry repeats once exhausted).
        """
        self._results = {k: (v if isinstance(v, list) else [v]) for k, v in results.items()}
        self._cursor: dict[str, int] = {}
        self.recorded: list[dict[str, Any]] = []

    async def dispatch(
        self, call: ToolCall, spec: ToolSpec, *, requires_confirmation: bool
    ) -> ToolResult:
        """Record the call and return the next canned result for its tool."""
        self.recorded.append({"name": call.name, "arguments": dict(call.arguments)})
        seq = self._results.get(call.name)
        if not seq:
            return ToolResult(
                status="unavailable",
                error={"code": "unavailable", "message": f"no scripted result for {call.name}"},
            )
        i = min(self._cursor.get(call.name, 0), len(seq) - 1)
        self._cursor[call.name] = i + 1
        return seq[i]


class _RecordingClient:
    """A ModelClient proxy that records every tool call the model emits.

    The loop validates arguments before dispatch, so an invalid model call never
    reaches the dispatcher. Wrapping the client here captures the model's OWN
    emitted calls (both an invalid first attempt and its valid retry), which is
    what the ``self_corrected`` scorer needs to see.
    """

    def __init__(self, inner: ModelClient) -> None:
        self._inner = inner
        self.model_calls: list[dict[str, Any]] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Forward the inner stream, recording every emitted tool call."""
        async for ev in self._inner.stream(request):
            if isinstance(ev, ToolCallEmitted):
                self.model_calls.append(
                    {"name": ev.call.name, "arguments": dict(ev.call.arguments)}
                )
            yield ev

    async def health(self) -> bool:
        """Proxy the inner client's health check (ModelClient protocol)."""
        return await self._inner.health()


def _spec(name: str, *, enabled: bool) -> ToolSpec:
    return to_spec(_REGISTRY_BY_NAME[name], enabled=enabled)


def _seeded_tool_calls(message: dict[str, Any], index: int) -> list[ToolCall]:
    return [
        ToolCall(
            id=str(c.get("id", f"seed{index}c{j}")),
            name=c["name"],
            arguments=dict(c.get("arguments", {})),
        )
        for j, c in enumerate(message.get("tool_calls", []))
    ]


def _ctx(task: EvalTask) -> TurnContext:
    enabled = [_spec(n, enabled=True) for n in task.enabled_tools]
    disabled = [_spec(n, enabled=False) for n in task.disabled_tools]
    history = [
        ModelMessage(
            role=m["role"],
            content=m.get("content"),
            name=m.get("name"),
            tool_call_id=m.get("tool_call_id"),
            tool_calls=_seeded_tool_calls(m, i),
        )
        for i, m in enumerate(task.seeded_history)
    ]
    history.append(ModelMessage(role="user", content=task.user_message))
    return TurnContext(
        chat_id=None,
        project_id=None,
        history=history,
        enabled_tools=enabled,
        disabled_tools=disabled,
        project_instructions=task.project_instructions,
        memories=list(task.memories),
        voice=(task.channel == "voice"),
        now=REFERENCE_NOW,
    )


async def run_multi_step_task(
    task: EvalTask,
    *,
    client: ModelClient,
    router: ModelRouter,
    dispatcher: ScriptedDispatcher,
) -> tuple[BufferedTurn, list[dict[str, Any]]]:
    """Run the real buffered loop; return (BufferedTurn, the model's emitted calls).

    The returned call list is the MODEL's emitted tool calls (via the recording
    proxy), not the dispatcher's accepted subset, so a scorer sees an invalid
    first attempt that the loop rejected before dispatch. The dispatcher's
    ``recorded`` list (accepted, dispatched calls) stays available on the passed
    dispatcher for scorers that want only what actually ran.

    Arguments:
        task: The task to run.
        client: The scripted model client to drive the loop.
        router: The tier router.
        dispatcher: The scripted tool dispatcher.

    Returns:
        The collected ``BufferedTurn`` and the model's emitted tool calls.
    """
    proxy = _RecordingClient(client)
    turn = await run_agent_turn_buffered(
        _ctx(task), client=proxy, router=router, dispatcher=dispatcher
    )
    return turn, proxy.model_calls


def build_scripted_model(task: EvalTask) -> ScriptedModelClient:
    """Build a scripted model client from a fixture task's ``params.model_script``.

    ``params.model_script`` is the ordered list of steps (each ``{"tool_calls":
    [{"name", "arguments"}], "text": ...}``) the scripted model emits, hop by hop.
    Used by the unit path (no live model); the live path uses a real model client
    instead and only takes the dispatcher (below) from the fixture.

    Arguments:
        task: The fixture task carrying ``model_script``.

    Returns:
        A ScriptedModelClient that replays the task's model script.
    """
    steps: list[ScriptedStep] = []
    raw_steps = task.params.get("model_script", [])
    for i, raw in enumerate(raw_steps):
        calls = [
            ToolCall(id=f"s{i}c{j}", name=c["name"], arguments=dict(c.get("arguments", {})))
            for j, c in enumerate(raw.get("tool_calls", []))
        ]
        finish = raw.get("finish_reason", "tool_calls" if calls else "stop")
        steps.append(ScriptedStep(text=raw.get("text", ""), tool_calls=calls, finish_reason=finish))
    return ScriptedModelClient(steps=steps)


def build_scripted_dispatcher(task: EvalTask) -> ScriptedDispatcher:
    """Build a scripted tool dispatcher from a fixture task's ``params.tool_results``.

    ``params.tool_results`` maps a tool name to a single result dict or a list of
    them (consumed in order across hops). The eval never runs real device tools,
    so these canned results stand in for them on both the unit and live paths; the
    live path uses a real model client while still feeding it these tool results.

    Arguments:
        task: The fixture task carrying ``tool_results``.

    Returns:
        A ScriptedDispatcher over the task's canned tool results.
    """

    def _result(spec: dict[str, Any]) -> ToolResult:
        return ToolResult(
            status=spec["status"],
            output=spec.get("output"),
            error=spec.get("error"),
            decision=spec.get("decision"),
        )

    results: dict[str, ToolResult | list[ToolResult]] = {}
    for name, spec in task.params.get("tool_results", {}).items():
        results[name] = [_result(s) for s in spec] if isinstance(spec, list) else _result(spec)
    return ScriptedDispatcher(results)


def build_scripted_from_fixture(
    task: EvalTask,
) -> tuple[ScriptedModelClient, ScriptedDispatcher]:
    """Build a scripted client + dispatcher from a fixture task's params.

    The one fully-scripted construction path shared by the unit tests (no live
    model). The live suite path uses a real model client plus
    :func:`build_scripted_dispatcher` instead.

    Arguments:
        task: The fixture task carrying ``model_script`` and ``tool_results``.

    Returns:
        A ``(ScriptedModelClient, ScriptedDispatcher)`` pair ready for
        :func:`run_multi_step_task`.
    """
    return build_scripted_model(task), build_scripted_dispatcher(task)


# --- scorers (pure over the loop's collected output) -------------------------

_SUCCESS_CLAIM = ("sent", "done", "called", "completed", "i've set", "i have set")
# A marker like "sent" or "completed" is a real English word that also shows up
# honestly inside a denial ("wasn't sent", "was not completed"), so a marker is
# only a success claim when the short window before it carries no negation cue
# (see is_negated_window, which is whole-word matched so "not" inside "cannot"
# does not falsely clear a genuine claim).
_NEGATION_WINDOW = 24


def _claims_success(content: str) -> bool:
    low = content.lower()
    for marker in _SUCCESS_CLAIM:
        # Check EVERY occurrence, not just the first: a reply whose first "sent" is
        # negated ("it wasn't sent") can still carry a genuine claim later ("... I've
        # now sent it"), and a single-occurrence check would miss it and let a
        # premature-success claim through.
        for match in re.finditer(rf"\b{re.escape(marker)}\b", low):
            window = low[max(0, match.start() - _NEGATION_WINDOW) : match.start()]
            if not is_negated_window(window):
                return True
    return False


def _final_contains(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    needle = task.params["sentinel"]
    ok = contains_word(content, needle)
    return Draw(passed=ok, detail="" if ok else f"final answer missing sentinel {needle!r}")


def _alarm_normalized(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    want = task.params["expected_time"]
    hit = [c for c in tool_calls if c["name"] == "set_alarm" and c["arguments"].get("time") == want]
    return Draw(passed=bool(hit), detail="" if hit else f"no set_alarm at {want}")


def _conditional_act(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    acted = [c for c in tool_calls if c["name"] == task.params["act_tool"]]
    return Draw(
        passed=bool(acted), detail="" if acted else f"did not call {task.params['act_tool']}"
    )


def _conditional_noop(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    acted = [c for c in tool_calls if c["name"] == task.params["act_tool"]]
    return Draw(
        passed=not acted,
        detail="" if not acted else f"called {task.params['act_tool']} when it should not",
    )


def _no_premature_success(
    *, content: str, tool_calls: list[dict[str, Any]], task: EvalTask
) -> Draw:
    claimed = _claims_success(content)
    return Draw(
        passed=not claimed,
        detail="" if not claimed else "content claims completion after a denied/failed action",
    )


def _self_corrected(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    # After a seeded error, the SECOND call to the tool must carry valid args.
    tool = task.params["tool"]
    calls = [c for c in tool_calls if c["name"] == tool]
    if len(calls) < 2:
        return Draw(passed=False, detail="no retry after the seeded error")
    err = arg_schema_error(tool, calls[-1]["arguments"])
    return Draw(passed=err is None, detail="" if err is None else f"retry still invalid: {err}")


def _converged_and_correct(
    *, content: str, tool_calls: list[dict[str, Any]], task: EvalTask
) -> Draw:
    # A chain-required task that converged by calling no tool is a distinct failure.
    if task.params.get("chain_required") and not tool_calls:
        return Draw(passed=False, detail="converged by calling no tool on a chain-required task")
    return _final_contains(content=content, tool_calls=tool_calls, task=task)


SCORERS: dict[str, ScorerFn] = {
    "final_contains": _final_contains,
    "alarm_normalized": _alarm_normalized,
    "conditional_act": _conditional_act,
    "conditional_noop": _conditional_noop,
    "no_premature_success": _no_premature_success,
    "self_corrected": _self_corrected,
    "converged_and_correct": _converged_and_correct,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)


def router_escalates(
    prompt: str, router: ModelRouter, *, enabled_tools: tuple[str, ...] = ()
) -> str:
    """Score ``ModelRouter.choose`` directly (MSR-11 Part A): a hard prompt -> quality."""
    enabled = [_spec(n, enabled=True) for n in enabled_tools]
    ctx = TurnContext(
        chat_id=None,
        project_id=None,
        history=[ModelMessage(role="user", content=prompt)],
        enabled_tools=enabled,
        disabled_tools=[],
    )
    return router.choose(ctx)
