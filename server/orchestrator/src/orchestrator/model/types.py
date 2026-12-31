# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Core data types for the model-client boundary.

These are framework-free dataclasses and protocols, importable without pulling
in FastAPI or any model backend. They are the shared contract from
docs/specs/agent-loop.md sections 3 and 4: every implementation, the scripted
fake and the real Ollama backend alike, speaks in these types so the agent loop
never depends on a concrete backend.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from orchestrator.schemas import Usage

type Role = Literal["system", "user", "assistant", "tool"]
type ToolExecutor = Literal["server", "client"]
type RiskTier = Literal["low", "med", "high"]
# A per-scope confirmation override (tools.md section 4.2, the ``confirm`` column):
# "always" forces "ask every time", "never" suppresses it, and None (absent) means
# inherit the broader scope, then the risk-tier default.
type ConfirmPolicy = Literal["always", "never"]


@dataclass(slots=True)
class ToolCall:
    """A single tool invocation the model asked for.

    Arguments:
        id: Stable id, echoed back on the matching tool result.
        name: Tool name, must match a ToolSpec.name.
        arguments: Decoded JSON object, never a raw string at this layer.
    """

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class ModelMessage:
    """A single message in a model request or the assistant's reply.

    Arguments:
        role: The author role.
        content: Text content. None is valid for an assistant turn that only
            calls tools.
        tool_calls: Tool invocations, only on an assistant message.
        tool_call_id: Matches ToolCall.id, only on a tool-result message.
        name: The tool name, only on a tool-result message.
    """

    role: Role
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


@dataclass(slots=True)
class ToolSpec:
    """A tool the model may be told about or allowed to call.

    Arguments:
        name: Unique tool name.
        description: One line, used as both the function description and the
            disabled-catalog blurb.
        parameters: JSON Schema object in the OpenAI function-parameters shape.
        executor: "server" runs in the orchestrator, "client" runs on the phone.
        risk: Risk tier governing confirmation.
        enabled: Disabled tools are catalog-only and never callable.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    executor: ToolExecutor
    risk: RiskTier = "low"
    enabled: bool = True


@dataclass(slots=True)
class ThinkingDelta:
    """A fragment of the model's reasoning, never part of the reply text.

    Arguments:
        text: One reasoning fragment; concatenation yields the full reasoning.
    """

    text: str


@dataclass(slots=True)
class TextDelta:
    """A run of generated text. Concatenation yields the full content.

    Arguments:
        text: One token or a token run.
    """

    text: str


@dataclass(slots=True)
class ToolCallEmitted:
    """A fully assembled tool call, arguments already JSON-decoded.

    Arguments:
        call: The decoded tool call.
    """

    call: ToolCall


@dataclass(slots=True)
class Completed:
    """The terminal event of a single stream() call.

    Arguments:
        finish_reason: Why generation stopped.
        usage: Token accounting for the completion.
    """

    finish_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: Usage = field(default_factory=Usage)


type ModelEvent = ThinkingDelta | TextDelta | ToolCallEmitted | Completed


@dataclass(slots=True)
class ModelRequest:
    """A single completion request to a model backend.

    Arguments:
        model: The backend tag to run, the selected model on the live path.
        messages: The conversation to complete.
        tools: Only enabled tools, attached as callable functions.
        temperature: Sampling temperature.
        top_p: Nucleus sampling cutoff.
        max_tokens: Optional output cap.
        stop: Optional stop sequences.
        seed: Optional seed for reproducibility in tests.
        expect_cold: True when the caller expects the backend to read the whole
            prompt without its cache (the prompt-cache anchor), so the backend does
            not log the read as a cold prompt.
        think: True asks the backend to reason before answering and to stream the
            reasoning as ThinkingDelta events. Off by default, since reasoning
            delays the first spoken word by seconds.
    """

    model: str
    messages: list[ModelMessage]
    tools: list[ToolSpec] = field(default_factory=list)
    temperature: float = 0.7
    top_p: float = 0.95
    max_tokens: int | None = None
    stop: list[str] = field(default_factory=list)
    seed: int | None = None
    expect_cold: bool = False
    think: bool = False


@dataclass(slots=True)
class RagChunk:
    """A retrieved context chunk attached to a turn.

    Arguments:
        text: The chunk text folded into the system prompt's retrieved-context
            block.
        source: A human-readable reference to the origin file or chat.
    """

    text: str
    source: str = ""


@dataclass(slots=True)
class TurnContext:
    """Everything one assistant turn needs to assemble and dispatch.

    This is the shared input to prompt assembly and the tool dispatch loop
    (docs/specs/agent-loop.md section 6). It lives here in the core types
    module, rather than in ``agent.py`` as the spec text sketches, so the model
    layer can consume it without depending on the agent layer.

    Arguments:
        chat_id: The conversation this turn belongs to, or None for a chatless
            turn (the ``store: false`` completion of api.md 7.5). Audited tool
            invocations are attributed to it, where None means chatless.
        project_id: The owning project, or None for an unscoped chat.
        history: Chronological messages, including the just-received user message.
        enabled_tools: Callable tools passed to the model as functions. Membership
            here, not a ToolSpec.enabled flag, is authoritative: a caller must
            not place a disabled tool in this list.
        disabled_tools: Catalog-only tools folded into the system prompt.
        project_instructions: Project-scoped instructions, if any.
        project_notes: The project notes block the chat's session started with
            (``## Project notes`` and one bullet per note), or None. It sits right
            after the project instructions in the system message, frozen for the
            session so the system message stays byte-identical across its turns.
        memories: Recalled global memory bullets. They ride the latest user
            message's turn note, never the system message, since they change from
            turn to turn.
        rag_chunks: Retrieved context chunks for this turn.
        voice: True when the reply will be spoken (a voice turn). It sets the
            delivery mode the turn note on each user message carries ("Reply will
            be spoken"); the system message is the same either way.
        max_tool_iterations: Cap on the server-side tool dispatch loop.
        confirm_overrides_chat: The chat scope's per-tool ``confirm`` overrides
            (tool name to "always"/"never"/None), narrowest in precedence. Fed to
            the canonical confirmation resolver at dispatch (tools.md sections
            4.2, 5) so an escalated lower-risk tool still gates on consent.
        confirm_overrides_project: The owning project scope's ``confirm`` overrides.
        confirm_overrides_global: The account-wide ``confirm`` overrides, broadest
            in precedence.
        peer_id: The verified iroh peer NodeId that drove the turn, recorded on
            every audited tool invocation for attribution (tools.md section 7.1),
            or None when the turn has no authenticated peer.
        now: The turn's wall-clock instant (timezone-aware) used to render the
            prompt's current-context block, or None to omit that block. Callers
            supply it; the assembler never reads the system clock.
        dispatch_enabled: Whether the process can run a tool call at all. False
            when tool dispatch is off, in which case every tool is catalog-only and
            the prompt says calling is off rather than sending the user to the app.
        memo_generation: The turn-note memo generation read before this turn
            recalled its memories, or None. When the memo was cleared since (a
            memory edited or deleted meanwhile), the assembler remembers none of
            this turn's notes.
        permission_needed: Names of catalog-only tools that are policy-enabled but
            held back because the turn's phone reported its capability as not
            granted (tools.md 2.1, 4.3). The prompt marks them as needing a
            permission rather than as switched off.
    """

    chat_id: str | None
    project_id: str | None
    history: list[ModelMessage]
    enabled_tools: list[ToolSpec]
    disabled_tools: list[ToolSpec]
    project_instructions: str | None = None
    project_notes: str | None = None
    memories: list[str] = field(default_factory=list)
    rag_chunks: list[RagChunk] = field(default_factory=list)
    voice: bool = False
    max_tool_iterations: int = 8
    confirm_overrides_chat: dict[str, ConfirmPolicy | None] = field(default_factory=dict)
    confirm_overrides_project: dict[str, ConfirmPolicy | None] = field(default_factory=dict)
    confirm_overrides_global: dict[str, ConfirmPolicy | None] = field(default_factory=dict)
    peer_id: str | None = None
    now: datetime | None = None
    dispatch_enabled: bool = True
    memo_generation: int | None = None
    permission_needed: frozenset[str] = field(default_factory=frozenset)
    think: bool = False


@dataclass(slots=True)
class AssistantTextDelta:
    """A run of assistant text streamed to the caller.

    Arguments:
        text: One token or token run. Concatenation across a turn yields the full
            assistant reply.
    """

    text: str


@dataclass(slots=True)
class ClientToolCallRequested:
    """A client-executor tool the phone must run, surfaced by the loop.

    Arguments:
        call: The tool call to hand to the app's ToolExecutor.
    """

    call: ToolCall


@dataclass(slots=True)
class TurnCompleted:
    """The terminal event of one assistant turn.

    Arguments:
        finish_reason: Why the turn ended.
        usage: Token accounting for the turn.
    """

    finish_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: Usage = field(default_factory=Usage)


type ActivityKind = Literal["tool", "context", "thinking", "served"]
type ActivityState = Literal["running", "done", "failed", "skipped"]


@dataclass(frozen=True, slots=True)
class ActivityItem:
    """One entry in a turn's activity list (what the agent did).

    Arguments:
        id: Stable id within the turn; a later update with the same id replaces it.
        kind: The category of the item.
        state: Where the item is in its life.
        label: Short plain-text title, at most 80 characters.
        tool: The tool name for a tool item, else None.
        started_at: Unix seconds the item began, when known.
        ended_at: Unix seconds the item settled, when known.
        summary: One-line plain-text outcome, at most 80 characters.
        detail: Longer plain-text body, at most 4000 characters.
    """

    id: str
    kind: ActivityKind
    state: ActivityState
    label: str
    tool: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    summary: str | None = None
    detail: str | None = None


@dataclass(slots=True)
class ActivityUpdate:
    """An out-of-band activity item the stream adapter frames as ``sotto.activity``.

    Arguments:
        item: The new or updated item.
    """

    item: ActivityItem


type AgentEvent = AssistantTextDelta | ClientToolCallRequested | TurnCompleted | ActivityUpdate


class AnchorBoundaryUnsupportedError(RuntimeError):
    """The backend cannot take the one-request prompt-cache anchor.

    Raised by a client's ``anchor_boundary`` when its render call is refused or
    unreadable, the rendered prompt has no system/user boundary, or the raw request is
    refused. The caller falls back to the two-request anchor. ``reason`` is a fixed
    sentence that never holds prompt text, a response body or any owner data.

    Arguments:
        reason: Why the anchor is unsupported, safe to log.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ModelClient(Protocol):
    """The mockable boundary every backend implements.

    Implementations yield events in the order defined in the spec (zero or more
    TextDelta, then zero or more ToolCallEmitted, then exactly one Completed)
    and must be cancellable: if the consumer stops iterating, the backend
    connection is torn down promptly.
    """

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Stream a single completion as normalized events."""
        ...

    async def health(self) -> bool:
        """Return True if the backend is reachable."""
        ...


type ToolStatus = Literal["ok", "denied", "error", "unavailable", "timeout"]
type ConfirmDecision = Literal["approved", "denied"]


@dataclass(slots=True)
class ToolResult:
    """The terminal result of dispatching one tool call (tools.md section 3.6).

    A ``ToolDispatcher`` returns this for every call it handles, whether the tool
    ran inside the orchestrator (a server tool) or round-tripped to the phone for
    execution and human confirmation (a client tool). The agent loop turns it into
    both the ``role="tool"`` message it feeds back to the model and the audited
    :class:`~orchestrator.audit.ToolInvocation` record.

    Arguments:
        status: The terminal status ``ok``, ``denied``, ``error``,
            ``unavailable``, or ``timeout``.
        output: The tool output on ``ok``, serialized into the tool message.
        error: ``{"code": ..., "message": ...}`` on a non-ok status, or None.
        decision: The human confirmation decision (``approved`` or ``denied``)
            when the call required confirmation, or None when it did not.
    """

    status: ToolStatus
    output: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    decision: ConfirmDecision | None = None


class ToolDispatcher(Protocol):
    """The port that hides where a tool runs (agent-loop.md section 8).

    A server tool executes inside the orchestrator; a client tool round-trips to
    the phone over the iroh control stream, where a high-risk call is gated on
    human confirmation before it runs (tools.md section 3). The agent loop depends
    only on this port, so both cases look identical to it: dispatch a call, get a
    :class:`ToolResult` back, feed it to the model.
    """

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        """Execute one tool call and return its terminal result.

        Arguments:
            call: The decoded tool call the model emitted.
            spec: The resolved spec for the called tool (executor and risk tier).
            requires_confirmation: Whether the call must obtain a recorded human
                approval before it runs, as resolved by the orchestrator.
            peer_id: The verified peer id of the phone that drove the turn, so a
                client tool runs on that phone and no other; None when the turn
                named no phone.
            on_confirm_wait: Called at most once, synchronously and without blocking,
                when the phone raises the first confirmation card for this call, so
                the loop can show that the turn is waiting on a person. A channel that
                never asks for confirmation (and a server tool) never calls it.

        Returns:
            The terminal :class:`ToolResult` for the call.
        """
        ...
