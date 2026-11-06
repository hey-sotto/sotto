# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Build a ModelRequest from the REAL PromptAssembler and real tool schemas.

The eval harness must exercise the same prompt assembly and tool schemas the
production agent loop uses, not a hand-rolled approximation. This module is the
only place the harness reaches into ``orchestrator.agent`` and
``orchestrator.tools`` to build a ``ModelRequest`` from an ``EvalTask`` (#379).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..agent import PromptAssembler
from ..model.types import ModelMessage, ModelRequest, ToolCall, ToolSpec, TurnContext
from ..tools import _REGISTRY_BY_NAME, to_spec
from .types import EvalTask

# A fixed reference instant so temporal fixtures have stable answer keys (a hardcoded
# live date would rot the keys daily and break frozen evals): Friday, 14:30 Pacific
# daylight time. A named fixed offset rather than ZoneInfo("America/Los_Angeles"):
# the rendered stamp is identical ("PDT"), but this module is imported by the live
# server (main -> eval_rest -> runner), so it must not need the IANA tz database to
# start.
REFERENCE_NOW = datetime(2026, 8, 21, 14, 30, tzinfo=timezone(timedelta(hours=-7), "PDT"))

# The eval's default assembler: the production persona and notes lookup, but no memo of
# user-message notes, so every user message in a task (seeded history included) carries
# the REFERENCE_NOW note in that task's mode, whatever tasks ran before it.
EVAL_ASSEMBLER = PromptAssembler()


def _seeded_tool_calls(message: dict, index: int) -> list[ToolCall]:
    """Rebuild a seeded assistant message's tool calls from its fixture record.

    A seeded assistant turn that made a tool call carries ``tool_calls`` in the
    fixture; without rebuilding them the assembled prompt would show a bare
    assistant turn followed by a tool result whose ``tool_call_id`` references a
    call that is no longer present, corrupting the conversation the model scores
    against (#379). The multi_step loop builds its context through
    ``build_turn_context`` too, so this is the one copy of the reconstruction.

    Arguments:
        message: The raw seeded-history message record.
        index: The message's position, used to synthesize a stable call id when
            the fixture omits one.

    Returns:
        The message's tool calls as ToolCall objects (empty when it made none).
    """
    return [
        ToolCall(
            id=str(call.get("id", f"seed{index}c{j}")),
            name=call["name"],
            arguments=dict(call.get("arguments", {})),
        )
        for j, call in enumerate(message.get("tool_calls", []))
    ]


def _spec_for(name: str, *, enabled: bool) -> ToolSpec:
    """Look up a tool by name and serialize it with the real schema builder.

    Arguments:
        name: The tool's registered name.
        enabled: Whether the tool should be built as callable (enabled) or
            catalog-only (disabled).

    Returns:
        The ToolSpec for the named tool.
    """
    descriptor = _REGISTRY_BY_NAME[name]
    return to_spec(descriptor, enabled=enabled)


def build_turn_context(task: EvalTask) -> TurnContext:
    """Translate an EvalTask into the TurnContext the real agent loop consumes.

    Arguments:
        task: The eval task definition.

    Returns:
        A TurnContext with the task's seeded history, enabled/disabled tools,
        project instructions, memories, voice flag, and the pinned REFERENCE_NOW.
        It carries no project notes block: no task is in a project with notes.
    """
    enabled = [_spec_for(name, enabled=True) for name in task.enabled_tools]
    disabled = [_spec_for(name, enabled=False) for name in task.disabled_tools]

    history: list[ModelMessage] = [
        ModelMessage(
            role=message["role"],
            content=message.get("content"),
            name=message.get("name"),
            tool_call_id=message.get("tool_call_id"),
            tool_calls=_seeded_tool_calls(message, index),
        )
        for index, message in enumerate(task.seeded_history)
    ]
    history.append(ModelMessage(role="user", content=task.user_message))

    return TurnContext(
        chat_id=None,
        project_id=None,
        history=history,
        enabled_tools=enabled,
        disabled_tools=disabled,
        project_instructions=task.project_instructions,
        project_notes=None,
        memories=list(task.memories),
        voice=(task.channel == "voice"),
        now=REFERENCE_NOW,
    )


def build_request(
    task: EvalTask,
    *,
    model: str,
    temperature: float = 0.0,
    seed: int | None = None,
    assembler: PromptAssembler = EVAL_ASSEMBLER,
) -> ModelRequest:
    """Build a ModelRequest for an eval task using the real PromptAssembler.

    Arguments:
        task: The eval task definition.
        model: The resolved backend model tag to request.
        temperature: Sampling temperature. Defaults to 0.0 for eval determinism.
        seed: Optional seed for reproducibility.
        assembler: The PromptAssembler to use. Defaults to ``EVAL_ASSEMBLER``,
            the production prompt without a memo of earlier notes. The model tag
            is passed to ``build`` so the assembler adds that model's notes block,
            as the live loop does, so a caller that wants the two to match must
            pass the tag the loop runs on.

    Returns:
        The assembled ModelRequest, ready to send to a model backend.
    """
    ctx = build_turn_context(task)
    messages, tools = assembler.build(ctx, model=model)
    return ModelRequest(
        model=model,
        messages=messages,
        tools=tools,
        temperature=temperature,
        seed=seed,
    )
