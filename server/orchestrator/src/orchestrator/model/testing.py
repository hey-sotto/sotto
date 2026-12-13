# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Deterministic model clients for tests.

ScriptedModelClient is the shared fixture both sides of the agent-loop contract
build against. EchoModelClient is the literal replacement for the old echo
behavior, used in smoke tests. Neither touches the network or a model, so the
default suite runs with no GPU. See docs/specs/agent-loop.md section 9.
:func:`live_test_model` picks the model the live ``gpu`` suite runs on.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from orchestrator.model.types import (
    Completed,
    ModelEvent,
    ModelRequest,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallEmitted,
)
from orchestrator.schemas import Usage


@dataclass(slots=True)
class ScriptedStep:
    """One scripted model turn: what stream() yields on the next call.

    Arguments:
        thinking: Emitted as one or more ThinkingDelta before any text or tool
            call, split by chunk_size.
        text: Emitted as one or more TextDelta, split by chunk_size.
        tool_calls: Emitted as ToolCallEmitted after the text.
        finish_reason: The terminal finish reason.
        usage: Token accounting reported on Completed.
        chunk_size: Characters per TextDelta, to exercise streaming.
    """

    thinking: str = ""
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: Literal["stop", "tool_calls", "length", "error"] = "stop"
    usage: Usage = field(default_factory=Usage)
    chunk_size: int = 8


class ScriptedModelClient:
    """A ModelClient driven by a fixed list of steps or a request matcher."""

    def __init__(
        self,
        steps: list[ScriptedStep] | None = None,
        *,
        matcher: Callable[[ModelRequest], ScriptedStep] | None = None,
    ) -> None:
        """Initialize the client.

        Arguments:
            steps: Steps consumed in order, one per stream() call.
            matcher: Optional function that picks a step from the request,
                used for branch tests. Takes precedence over steps.
        """
        self._steps = list(steps or [])
        self._matcher = matcher
        self._index = 0
        self.calls: list[ModelRequest] = []

    def _next(self, request: ModelRequest) -> ScriptedStep:
        if self._matcher is not None:
            return self._matcher(request)
        if self._index >= len(self._steps):
            raise RuntimeError(
                f"ScriptedModelClient exhausted after {len(self._steps)} step(s); "
                "add more steps or use a matcher"
            )
        step = self._steps[self._index]
        self._index += 1
        return step

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Yield the next scripted step as normalized events."""
        self.calls.append(request)
        step = self._next(request)
        for i in range(0, len(step.thinking), step.chunk_size):
            yield ThinkingDelta(step.thinking[i : i + step.chunk_size])
        for i in range(0, len(step.text), step.chunk_size):
            yield TextDelta(step.text[i : i + step.chunk_size])
        for call in step.tool_calls:
            yield ToolCallEmitted(call)
        yield Completed(step.finish_reason, step.usage)

    async def health(self) -> bool:
        """Always healthy."""
        return True


class FakeModelClient:
    """A ModelClient whose health() result is fixed, for readiness tests.

    ScriptedModelClient and EchoModelClient are always healthy. The readiness
    probe (issue #23) needs both legs, so this fake takes the health verdict as a
    constructor flag. Its stream() yields a single empty completion; readiness
    never calls it, so the body is intentionally minimal.
    """

    def __init__(self, *, healthy: bool = True) -> None:
        """Initialize the client.

        Arguments:
            healthy: The value health() reports.
        """
        self.healthy = healthy

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Yield a single terminal Completed event and nothing else."""
        yield Completed("stop", Usage())

    async def health(self) -> bool:
        """Report the configured health verdict."""
        return self.healthy


# The note PromptAssembler puts at the end of each user message. Stored chats keep the
# earlier capitalized "[Sotto:" form, so both are accepted.
_TURN_NOTE = re.compile(r"\n\n\[[Ss]otto: [^\]\n]*\]\Z")


class EchoModelClient:
    """Echoes the last user message back as text. The old echo, behind the port.

    It echoes what the user typed, so the note the assembler adds to the end of that
    message is left off.
    """

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Yield the last user message as a single TextDelta, then stop."""
        last_user = next(
            (m.content for m in reversed(request.messages) if m.role == "user" and m.content),
            "",
        )
        last_user = _TURN_NOTE.sub("", last_user)
        if last_user:
            yield TextDelta(last_user)
        yield Completed("stop", Usage())

    async def health(self) -> bool:
        """Always healthy."""
        return True


# tests/conftest.py fills an unset SOTTO_MODEL with this stand-in, which no real
# backend has, so the live suite treats it as unset.
HERMETIC_MODEL = "sotto-test-model:latest"


def live_test_model(
    configured: str,
    resident: list[dict[str, Any]],
    installed: list[dict[str, Any]],
    recommended: str,
) -> str:
    """Pick the model the live ``gpu`` suite runs on.

    The suite runs against the production engine on the mini, where every loaded
    model stays resident (``OLLAMA_KEEP_ALIVE=-1``). Loading a model that is not
    already resident would leave a second large model in memory beside the one
    sotto serves, so a chat model that is already loaded is reused, the recommended
    one first. Only with none loaded does the recommended model get loaded.

    Arguments:
        configured: ``SOTTO_MODEL`` as set, or empty; the hermetic stand-in counts
            as empty.
        resident: The engine's ``/api/ps`` entries.
        installed: The engine's ``/api/tags`` entries, carrying ``capabilities``.
        recommended: The recommended model named in the packaged comparison.

    Returns:
        The tag to run the live tests on.
    """
    if configured and configured != HERMETIC_MODEL:
        return configured
    capabilities = {entry.get("name"): entry.get("capabilities") for entry in installed}
    chat_resident = [
        entry["name"]
        for entry in resident
        if entry.get("name")
        and (capabilities.get(entry["name"]) is None or "completion" in capabilities[entry["name"]])
    ]
    if recommended in chat_resident:
        return recommended
    return chat_resident[0] if chat_resident else recommended
