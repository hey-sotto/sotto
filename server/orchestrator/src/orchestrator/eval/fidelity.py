# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Build a ModelRequest from the REAL PromptAssembler and real tool schemas.

The eval harness must exercise the same prompt assembly and tool schemas the
production agent loop uses, not a hand-rolled approximation. This module is the
only place the harness reaches into ``orchestrator.agent`` and
``orchestrator.tools`` to build a ``ModelRequest`` from an ``EvalTask`` (#379).
"""

from __future__ import annotations

from ..agent import _DEFAULT_ASSEMBLER, PromptAssembler
from ..model.types import ModelMessage, ModelRequest, ToolSpec, TurnContext
from ..tools import _REGISTRY_BY_NAME, to_spec
from .types import EvalTask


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
        project instructions, memories, and voice flag.
    """
    enabled = [_spec_for(name, enabled=True) for name in task.enabled_tools]
    disabled = [_spec_for(name, enabled=False) for name in task.disabled_tools]

    history: list[ModelMessage] = [
        ModelMessage(
            role=message["role"],
            content=message.get("content"),
            name=message.get("name"),
            tool_call_id=message.get("tool_call_id"),
        )
        for message in task.seeded_history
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
    )


def build_request(
    task: EvalTask,
    *,
    model: str,
    temperature: float = 0.0,
    seed: int | None = None,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
) -> ModelRequest:
    """Build a ModelRequest for an eval task using the real PromptAssembler.

    Arguments:
        task: The eval task definition.
        model: The resolved backend model tag to request.
        temperature: Sampling temperature. Defaults to 0.0 for eval determinism.
        seed: Optional seed for reproducibility.
        assembler: The PromptAssembler to use. Defaults to the production
            instance so eval fidelity tracks the live prompt exactly.

    Returns:
        The assembled ModelRequest, ready to send to a model backend.
    """
    ctx = build_turn_context(task)
    messages, tools = assembler.build(ctx)
    return ModelRequest(
        model=model,
        messages=messages,
        tools=tools,
        temperature=temperature,
        seed=seed,
    )
