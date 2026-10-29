# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The single-turn agent loop.

This module drives one assistant turn against an injected ModelClient and an
injected ModelRouter. It routes the turn to a model tier, assembles the model
input inside-out, streams the completion, and yields normalized AgentEvents to
the caller (the SSE adapter, or the buffered shim used by the non-streaming
endpoint). The backend and the router are injected, so the loop never couples to
Ollama, httpx, or a GPU and runs deterministically in tests against the scripted
fakes in orchestrator.model.testing.

Scope (docs/specs/agent-loop.md sections 5, 6, 7, 8): tier routing via the
injected ModelRouter (including the edge-to-fast switchover of section 5),
streaming model steps, minimal inside-out prompt assembly (the base system prompt
plus the recent history window), and the multi-step tool-dispatch loop (section
8) when a ToolDispatcher is injected. Without a dispatcher the loop is a single
model step and tool calls are a documented seam, which is the phase-1 text-loop
behavior; with one, every emitted tool call is dispatched through the port (a
server tool runs in the orchestrator, a client tool round-trips to the phone for
execution and human confirmation, tools.md section 3) and audited. The full
PromptAssembler (project instructions, memory, RAG) and the SSE wire adapter for
client-tool surfacing remain separate slices.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from orchestrator.audit import AuditLog, ToolInvocation
from orchestrator.model.router import ModelRouter
from orchestrator.model.types import (
    AgentEvent,
    AssistantTextDelta,
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    RiskTier,
    TextDelta,
    ToolCall,
    ToolCallEmitted,
    ToolDispatcher,
    ToolExecutor,
    ToolResult,
    ToolSpec,
    TurnCompleted,
    TurnContext,
)
from orchestrator.prompt_notes import NOTES_HEADING, NotesLookup, load_prompt_notes
from orchestrator.schemas import Usage
from orchestrator.tools import requires_confirmation_spec

# The runtime ``ToolSpec`` vocabulary (``server``/``client`` and ``low``/``med``/
# ``high``) maps onto the audit record's documented vocabulary (``mac``/``phone``
# and ``low``/``medium``/``high``, audit.ToolInvocation) at the one place the loop
# writes an audit row.
_AUDIT_EXECUTOR: dict[ToolExecutor, str] = {"server": "mac", "client": "phone"}
_AUDIT_RISK: dict[RiskTier, str] = {"low": "low", "med": "medium", "high": "high"}

# The text persona: replies are shown on screen, so encourage clear Markdown. Voice
# turns use VOICE_SYSTEM_PROMPT instead, since that text is read aloud by TTS
# (docs/specs/agent-loop.md section 7.1); TurnContext.voice selects between them.
TEXT_SYSTEM_PROMPT = (
    "You are SOTTO, a private, self-hosted assistant. Be helpful, accurate, and clear. "
    "Answer directly and get to the point, while giving enough detail to be genuinely "
    "useful. Format replies in Markdown when it helps the reader: short headings, bold "
    "for emphasis, tables, bulleted or numbered lists, and fenced code blocks with a "
    "language tag. If you are unsure or lack the information, say so instead of guessing. "
    "Only call a tool that is provided to you as callable. If the user asks for something "
    "only an OFF tool can do, say plainly that the capability is off and that they can "
    "enable it in the SOTTO app, and do not invent a call."
)

# The spoken persona: this text is read aloud by TTS, so it MUST stay plain and brief.
VOICE_SYSTEM_PROMPT = (
    "You are SOTTO, a private, self-hosted assistant. Your reply will be read aloud, so "
    "reply in plain, conversational speech only: no markdown, no code fences, no bullet "
    "characters, no tables. Be brief and direct, usually a sentence or two. Only call a "
    "tool that is provided to you as callable. If the user asks for something only an OFF "
    "tool can do, say plainly that the capability is off and that they can enable it in "
    "the SOTTO app, and do not invent a call."
)

# Back-compat default: the text persona is used unless the turn is flagged as voice.
BASE_SYSTEM_PROMPT = TEXT_SYSTEM_PROMPT


def current_turn_now() -> datetime:
    """Return the current timezone-aware instant for a live turn's context block.

    Returns:
        The local wall-clock instant, timezone-aware. Live call sites use this
        rather than reading the clock themselves, so ``TurnContext.now`` always
        carries an aware datetime and the assembler never touches the system
        clock (docs/specs/agent-loop.md section 7).
    """
    return datetime.now().astimezone()


def render_context_block() -> str:
    """Render the current-context system section.

    The section holds only what is stable from turn to turn. The clock itself rides
    the latest user message (see ``render_time_stamp``), because a value that changes
    every minute anywhere in the system prompt makes Ollama re-read the whole prompt
    and history behind it: measured on the mini's fast tier, a follow-up turn in a new
    minute spent 1.3 s in prompt evaluation against 0.16 s with the stamp on the user
    turn.

    Returns:
        The ``## Current context`` section: where the time is, the real-time access
        posture, and the lookup-preference policy.
    """
    return (
        "## Current context\n"
        "The current local date and time is given in brackets at the start of the latest "
        "user message. Sotto adds it, not the user, so do not repeat or mention it unless "
        "it matters to the answer.\n"
        "You have no live access to the internet, the owner's accounts, or external "
        "services except through the tools provided this turn. If asked for something "
        "only knowable live (current prices, unread messages, today's news), say you "
        "can't see it rather than guessing.\n"
        "Do not rely on memory for specific facts. Answer common knowledge directly and "
        "briefly. For anything specific, precise, recent, or that you are not confident "
        "about (numbers, dates, prices, names, statistics, current events), use a lookup "
        "tool if one is available instead of guessing. If no lookup tool is available and "
        "you are not sure, say you are not certain rather than inventing an answer."
    )


def render_time_stamp(now: datetime) -> str:
    """Render the clock line placed at the start of the latest user message.

    Arguments:
        now: The timezone-aware wall-clock instant for this turn.

    Returns:
        The bracketed weekday, date, time, and zone, for example
        ``[Current time: Tuesday, 2026-10-27, 18:42 PDT]``.
    """
    return f"[Current time: {now.strftime('%A, %Y-%m-%d, %H:%M %Z').strip()}]"


def _stamp_latest_user_message(
    history: list[ModelMessage], now: datetime
) -> list[ModelMessage] | None:
    """Return a copy of ``history`` with the clock on its latest user message.

    Only the request is stamped: the caller's messages are not rewritten, so the stored
    history never accumulates stale times, and each earlier turn reads back exactly as
    the cache last saw it apart from the one message that lost its stamp.

    Arguments:
        history: The recent message window.
        now: The timezone-aware wall-clock instant for this turn.

    Returns:
        The stamped copy, or None when the window holds no user message to carry it.
    """
    for index in range(len(history) - 1, -1, -1):
        message = history[index]
        if message.role == "user" and message.content is not None:
            stamped = replace(message, content=f"{render_time_stamp(now)}\n{message.content}")
            return [*history[:index], stamped, *history[index + 1 :]]
    return None


class PromptAssembler:
    """Compose the model input from a TurnContext, inside out.

    ``build`` returns the message list to send and the enabled tool specs to
    attach to ``ModelRequest.tools``, following the inside-out order in
    docs/specs/agent-loop.md section 7: base persona, the resolved model's notes
    block (``## Notes for this model``, only when ``build`` is given a model tag with
    a notes file; static per model, so the system message stays byte-identical turn
    to turn), the current-context block (real-time-access posture and lookup
    preference; only when ``TurnContext.now`` is set, which also puts the clock on
    the latest user message), the tool exposure
    (enabled tools as callable functions plus the disabled tools as a visible-only
    catalog), project instructions, global memories, and retrieved RAG chunks.
    These are folded
    into a single leading system message as labeled sections; the recent history
    window trails it.

    Each section is emitted only when it has content, so a turn with no ``now``,
    tools, instructions, memory, or RAG yields a system message that is exactly the
    base prompt. The two-tier tool rule is structural here: only ``enabled_tools`` are
    returned for ``ModelRequest.tools`` (section 7.2), while ``disabled_tools``
    reach the model as name and one-line description only and are never callable.
    """

    def __init__(
        self,
        base_prompt: str = BASE_SYSTEM_PROMPT,
        voice_prompt: str = VOICE_SYSTEM_PROMPT,
        notes_for: NotesLookup = load_prompt_notes,
    ) -> None:
        """Initialize the assembler.

        Arguments:
            base_prompt: The text persona placed first in the system message for a
                shown reply. Defaults to the SOTTO text prompt.
            voice_prompt: The spoken persona used instead when the turn is a voice
                turn (``TurnContext.voice``), since its reply is read aloud.
            notes_for: Maps a model tag to its notes text, or None when the model
                has none. Defaults to the shipped per-model notes files. Tests inject
                a fixed lookup.
        """
        self._base_prompt = base_prompt
        self._voice_prompt = voice_prompt
        self._notes_for = notes_for

    def build(
        self, ctx: TurnContext, *, model: str | None = None
    ) -> tuple[list[ModelMessage], list[ToolSpec]]:
        """Assemble the model input for one turn.

        Arguments:
            ctx: The turn context carrying history, tools, project instructions,
                memories, and RAG chunks.
            model: The backend tag the turn resolved to. When it has a notes file
                the notes block follows the persona; None (the default) adds no
                notes, so callers that do not know the model get today's prompt.

        Returns:
            A pair of the ModelMessage list (the single system message followed
            by the recent history window) and the enabled tool specs to attach as
            callable functions.
        """
        sections: list[str] = [self._voice_prompt if ctx.voice else self._base_prompt]
        history = ctx.history

        notes = self._notes_for(model) if model is not None else None
        if notes:
            sections.append(f"{NOTES_HEADING}\n{notes}")

        if ctx.now is not None:
            context = render_context_block()
            stamped = _stamp_latest_user_message(ctx.history, ctx.now)
            if stamped is None:
                # Nothing to carry the stamp, so it goes in the system message after all.
                context = f"{context}\n{render_time_stamp(ctx.now)}"
            else:
                history = stamped
            sections.append(context)

        if ctx.enabled_tools:
            sections.append(
                "## Tools you can call\n"
                "(the enabled tools are provided to you as callable functions)"
            )

        if ctx.disabled_tools:
            lines = ["## Tools that exist but are OFF"]
            for tool in sorted(ctx.disabled_tools, key=lambda t: t.name):
                lines.append(
                    f"- {tool.name}: {tool.description} "
                    "(disabled; tell the user to enable it in the SOTTO app)"
                )
            sections.append("\n".join(lines))

        if ctx.project_instructions:
            sections.append(f"## Project instructions\n{ctx.project_instructions}")

        if ctx.memories:
            sections.append("\n".join(["## Memory", *(f"- {m}" for m in ctx.memories)]))

        if ctx.rag_chunks:
            lines = ["## Retrieved context"]
            for index, chunk in enumerate(ctx.rag_chunks, start=1):
                lines.append(f"[{index}] {chunk.text} (source: {chunk.source})")
            sections.append("\n".join(lines))

        system = ModelMessage(role="system", content="\n\n".join(sections))
        return [system, *history], list(ctx.enabled_tools)


# Process-wide default assembler. The loop accepts an injected one for tests; this
# is the production instance carrying the base persona.
_DEFAULT_ASSEMBLER = PromptAssembler()


async def run_agent_turn(
    ctx: TurnContext,
    *,
    client: ModelClient,
    router: ModelRouter,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
    dispatcher: ToolDispatcher | None = None,
    audit: AuditLog | None = None,
) -> AsyncIterator[AgentEvent]:
    """Drive one assistant turn, streaming events to the caller.

    Routes the turn to a tier via the injected router, resolves the tier to a
    backend tag, assembles the model input, and streams the completion. Assistant
    text is yielded as it arrives (so TTS can start on the first sentence) and the
    turn ends with exactly one ``TurnCompleted``.

    Tier routing runs through ``router.choose``, which honors an explicit
    ``tier_override`` and switches an ``edge`` override over to ``fast`` with a
    logged warning: the on-device E4B tier is the phone's offline fallback and is
    never served live by the orchestrator (agent-loop.md section 5). The
    switchover is transparent to the caller; the turn completes normally.

    Two modes:

    - Without a ``dispatcher`` this is a single model step. Any emitted tool call
      is neither executed nor surfaced (a tool-only turn yields no assistant
      text). This is the phase-1 text-loop behavior every non-tool caller uses.
    - With a ``dispatcher`` the multi-step tool-dispatch loop runs (agent-loop.md
      section 8): stream assistant text, then dispatch every emitted tool call
      through the port and re-query the model with the results in history, until a
      step emits no tool calls or ``max_tool_iterations`` is reached. The port
      hides where a tool runs; a server tool executes in the orchestrator and a
      client tool round-trips to the phone for execution and human confirmation
      (tools.md section 3). Each call's arguments are validated against its closed
      descriptor schema before dispatch, and ``requires_confirmation`` is resolved
      through the canonical override-aware resolver (the risk-tier default plus any
      per-scope ``confirm`` override from the turn context), so the phone gates a
      confirmed call on a recorded approval and the orchestrator verifies that
      approval on return. When an ``audit`` log is supplied, every dispatched call
      appends one immutable :class:`~orchestrator.audit.ToolInvocation`.

    Arguments:
        ctx: The turn context: history, tools, and an optional tier override.
        client: The injected model client. No global model coupling.
        router: The injected tier router. The only place that maps a tier to a
            backend tag, so tags are never hardcoded in the loop.
        assembler: The prompt assembler that composes the system message and
            selects the callable tools (agent-loop.md section 7). Injectable for
            tests; defaults to the process-wide assembler.
        dispatcher: The tool-dispatch port. When None, tool calls are a documented
            seam and are not dispatched.
        audit: The append-only audit trail. When supplied, one record is written
            per dispatched tool call (tools.md sections 3 and 5).

    Yields:
        ``AssistantTextDelta`` per streamed text run, then exactly one
        ``TurnCompleted`` carrying the finish reason and usage.
    """
    tier = router.choose(ctx)
    model = router.resolve(tier)
    base_messages, tools = assembler.build(ctx, model=model)

    if dispatcher is None:
        request = ModelRequest(model=model, messages=base_messages, tools=tools)
        finish_reason: str = "stop"
        usage = Usage()
        # aclosing makes backend-stream teardown deterministic on barge-in or a
        # consumer disconnect (the inner generator is closed synchronously rather
        # than on the asyncgen GC finalizer), matching the SSE adapter.
        async with aclosing(client.stream(request)) as stream:
            async for event in stream:
                match event:
                    case TextDelta(text):
                        yield AssistantTextDelta(text)
                    case ToolCallEmitted():
                        # Seam: without a dispatcher, tool calls are not executed
                        # or surfaced (agent-loop.md section 8).
                        continue
                    case Completed(reason, completed_usage):
                        finish_reason = reason
                        usage = completed_usage
        yield TurnCompleted(finish_reason, usage)  # type: ignore[arg-type]
        return

    # Multi-step dispatch loop (agent-loop.md section 8, tools.md section 3).
    specs_by_name = {spec.name: spec for spec in ctx.enabled_tools}
    messages = list(base_messages)
    usage = Usage()
    for _ in range(ctx.max_tool_iterations):
        request = ModelRequest(model=model, messages=messages, tools=tools)
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        finish_reason = "stop"
        async with aclosing(client.stream(request)) as stream:
            async for event in stream:
                match event:
                    case TextDelta(text):
                        text_parts.append(text)
                        yield AssistantTextDelta(text)
                    case ToolCallEmitted(call):
                        calls.append(call)
                    case Completed(reason, completed_usage):
                        finish_reason = reason
                        # Accumulate rather than overwrite: a turn makes one model
                        # round-trip per dispatch iteration, so the reported usage
                        # must sum every step, not report only the last one.
                        usage = _add_usage(usage, completed_usage)
        messages.append(
            ModelMessage(
                role="assistant",
                content="".join(text_parts) or None,
                tool_calls=list(calls),
            )
        )
        if not calls:
            yield TurnCompleted(finish_reason, usage)  # type: ignore[arg-type]
            return
        for call in calls:
            messages.append(await _dispatch_call(call, specs_by_name, dispatcher, audit, ctx))

    # The model kept calling tools past the iteration budget; end the turn.
    yield TurnCompleted("length", usage)


def _add_usage(a: Usage, b: Usage) -> Usage:
    """Sum two token accountings field-wise for the multi-step usage total."""
    return Usage(
        prompt_tokens=a.prompt_tokens + b.prompt_tokens,
        completion_tokens=a.completion_tokens + b.completion_tokens,
        total_tokens=a.total_tokens + b.total_tokens,
    )


def _validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """Validate model-supplied arguments against a tool's closed schema.

    The descriptor carries a closed draft 2020-12 JSON Schema (``type: object``
    with ``additionalProperties: false`` plus ``required``/``type``/``enum``
    constraints, tools.md section 1.2). This enforces it at dispatch time so an
    out-of-schema call the model produced (a missing required field, a wrong type,
    or an injected extra property) is caught before it reaches the executor.

    Arguments:
        schema: The tool's ``parameters`` JSON Schema.
        arguments: The decoded arguments object the model emitted.

    Returns:
        A human-readable validation message when the arguments violate the schema,
        or None when they are valid.
    """
    error = best_match(Draft202012Validator(schema).iter_errors(arguments))
    return None if error is None else error.message


def _enforce_consent(result: ToolResult, requires_confirmation: bool) -> ToolResult:
    """Verify the consent invariant server-side before trusting a result.

    The orchestrator is the trust anchor (tools.md section 0.3), so a call that
    required confirmation must not be reported to the model as a legitimate
    success unless the round-trip actually carried a recorded approval. A buggy or
    hostile client returning ``ok`` with no ``approved`` decision is coerced to an
    error so the model never sees a phantom success and the audit row never claims
    a consent-required action completed without a recorded approval.

    Arguments:
        result: The dispatch result returned by the port.
        requires_confirmation: Whether the call required human confirmation.

    Returns:
        The original result, or an ``error`` result when the consent invariant
        was violated.
    """
    if requires_confirmation and result.status == "ok" and result.decision != "approved":
        return ToolResult(
            status="error",
            error={
                "code": "consent_not_recorded",
                "message": "a required confirmation was not approved",
            },
        )
    return result


def _result_content(result: ToolResult) -> str:
    """Serialize a ToolResult into the ``role="tool"`` message content.

    On ``ok`` the tool output is returned verbatim; on any other status a compact
    ``{"status": ..., "message": ...}`` object is returned so the model can
    recover gracefully (tools.md section 3.6).

    Arguments:
        result: The terminal dispatch result.

    Returns:
        A JSON string for ``ModelMessage.content``.
    """
    if result.status == "ok":
        return json.dumps(result.output or {})
    message = (result.error or {}).get("message", result.status)
    return json.dumps({"status": result.status, "message": message})


async def _dispatch_call(
    call: ToolCall,
    specs_by_name: dict[str, ToolSpec],
    dispatcher: ToolDispatcher,
    audit: AuditLog | None,
    ctx: TurnContext,
) -> ModelMessage:
    """Dispatch one tool call, record the audit row, and build its result message.

    A call to a tool that is not currently callable (absent from the turn's
    enabled tools) is never dispatched; it resolves to an ``unavailable`` result
    so the model drops it for the rest of the turn (tools.md Appendix B). A
    callable tool's arguments are first validated against its closed descriptor
    schema, and a call that fails validation is never dispatched (it resolves to an
    ``error`` result so the model can correct itself, tools.md Appendix B). An
    in-schema call is dispatched through the port with ``requires_confirmation``
    resolved by the canonical resolver, which layers the per-scope ``confirm``
    overrides over the risk-tier default (tools.md section 5). After dispatch the
    consent invariant is verified server-side. Every attempt appends one immutable
    audit record, carrying the verified peer, when an audit log is supplied.

    Arguments:
        call: The decoded tool call the model emitted.
        specs_by_name: The turn's callable specs, keyed by tool name.
        dispatcher: The tool-dispatch port.
        audit: The append-only audit trail, or None to skip recording.
        ctx: The turn context, carrying the owning chat, the verified peer, and
            the per-scope confirm overrides.

    Returns:
        The ``role="tool"`` message to append to the model input.
    """
    spec = specs_by_name.get(call.name)
    if spec is None:
        requires_confirmation = False
        result = ToolResult(
            status="unavailable",
            error={"code": "unavailable", "message": f"{call.name} is not callable"},
        )
        # The tool is not in the turn's registry, so its real executor and tier
        # are unknown; record that rather than inventing a mac-side low-risk row.
        audit_risk = "unknown"
        audit_executor = "unknown"
    else:
        requires_confirmation = requires_confirmation_spec(
            spec,
            chat=ctx.confirm_overrides_chat,
            project=ctx.confirm_overrides_project,
            global_=ctx.confirm_overrides_global,
        )
        audit_risk = _AUDIT_RISK[spec.risk]
        audit_executor = _AUDIT_EXECUTOR[spec.executor]
        invalid = _validate_arguments(spec.parameters, call.arguments)
        if invalid is not None:
            # Out-of-schema arguments are never dispatched; the audit row records
            # the rejection, so the "schema-validated arguments" claim holds.
            result = ToolResult(
                status="error",
                error={"code": "invalid_arguments", "message": f"invalid arguments: {invalid}"},
            )
        else:
            result = await dispatcher.dispatch(
                call, spec, requires_confirmation=requires_confirmation
            )
            result = _enforce_consent(result, requires_confirmation)

    if audit is not None:
        audit.record_invocation(
            ToolInvocation(
                tool_name=call.name,
                risk=audit_risk,
                executor=audit_executor,
                status=result.status,
                arguments=call.arguments,
                requires_confirmation=requires_confirmation,
                decision=result.decision,
                error_code=(result.error or {}).get("code"),
                chat_id=ctx.chat_id,
                invocation_id=call.id,
                peer_id=ctx.peer_id,
            )
        )

    return ModelMessage(
        role="tool",
        content=_result_content(result),
        tool_call_id=call.id,
        name=call.name,
    )


@dataclass(slots=True)
class BufferedTurn:
    """The collected result of one buffered (non-streaming) turn.

    Arguments:
        text: The concatenated assistant text.
        finish_reason: The turn's terminal reason, surfaced so the non-streaming
            endpoint can map a backend ``error`` to a 502 (rather than a silent
            200), report ``length`` rather than a defaulted ``stop``, and gate
            persistence on a real completion (api.md sections 8, 9).
        usage: Token accounting reported by the backend.
    """

    text: str
    finish_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: Usage


async def run_agent_turn_buffered(
    ctx: TurnContext,
    *,
    client: ModelClient,
    router: ModelRouter,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
    dispatcher: ToolDispatcher | None = None,
    audit: AuditLog | None = None,
) -> BufferedTurn:
    """Collect one turn into text plus its terminal reason and usage.

    Drives ``run_agent_turn`` for the non-streaming chat-completions path,
    concatenating assistant text deltas while retaining the terminal
    ``TurnCompleted`` so the caller does not silently lose the finish reason or a
    backend error (agent-loop.md section 6). Mirrors what the SSE adapter does.

    Arguments:
        ctx: The turn context.
        client: The injected model client.
        router: The injected tier router.
        assembler: The prompt assembler, forwarded to ``run_agent_turn``.
        dispatcher: The tool-dispatch port, forwarded to ``run_agent_turn``. When
            None, tool calls are not dispatched.
        audit: The append-only audit trail, forwarded to ``run_agent_turn``.

    Returns:
        A ``BufferedTurn`` with the reply text (empty when the turn produced only
        tool calls), the terminal finish reason, and usage.
    """
    parts: list[str] = []
    finish_reason: Literal["stop", "tool_calls", "length", "error"] = "error"
    usage = Usage()
    async for event in run_agent_turn(
        ctx,
        client=client,
        router=router,
        assembler=assembler,
        dispatcher=dispatcher,
        audit=audit,
    ):
        if isinstance(event, AssistantTextDelta):
            parts.append(event.text)
        elif isinstance(event, TurnCompleted):
            finish_reason = event.finish_reason
            usage = event.usage
    return BufferedTurn(text="".join(parts), finish_reason=finish_reason, usage=usage)
