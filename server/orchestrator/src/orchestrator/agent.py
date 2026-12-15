# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The single-turn agent loop.

This module drives one assistant turn against an injected ModelClient on the
model tag the caller names. It assembles the model input inside-out, streams the
completion, and yields normalized AgentEvents to the caller (the SSE adapter, or
the buffered shim used by the non-streaming endpoint). The backend and the tag
are injected, so the loop never couples to Ollama, httpx, or a GPU and runs
deterministically in tests against the scripted fakes in
orchestrator.model.testing.

Scope (docs/specs/agent-loop.md sections 6, 7, 8): streaming model steps,
minimal inside-out prompt assembly (the base system prompt plus the recent
history window), and the multi-step tool-dispatch loop (section 8) when a
ToolDispatcher is injected. Without a dispatcher the loop is a single
model step and tool calls are a documented seam, which is the phase-1 text-loop
behavior; with one, every emitted tool call is dispatched through the port (a
server tool runs in the orchestrator, a client tool round-trips to the phone for
execution and human confirmation, tools.md section 3) and audited. The full
PromptAssembler (project instructions, memory, RAG) and the SSE wire adapter for
client-tool surfacing remain separate slices.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal, Protocol

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from orchestrator.activity import (
    ActivityCollector,
    context_items,
    make_item,
    think_item_id,
    tool_item_id,
)
from orchestrator.audit import AuditLog, ToolInvocation
from orchestrator.fast_replies import screen_request, template_reply
from orchestrator.model.types import (
    ActivityItem,
    ActivityUpdate,
    AgentEvent,
    AssistantTextDelta,
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    RiskTier,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallEmitted,
    ToolDispatcher,
    ToolExecutor,
    ToolResult,
    ToolSpec,
    TurnCompleted,
    TurnContext,
)
from orchestrator.project_notes import one_line
from orchestrator.prompt_notes import NOTES_HEADING, NotesLookup, load_prompt_notes
from orchestrator.schemas import Usage
from orchestrator.tools import display_for, item_state_for, requires_confirmation_spec
from orchestrator.turn_notes import TurnNoteMemo, turn_note_key

logger = logging.getLogger(__name__)

# The runtime ``ToolSpec`` vocabulary (``server``/``client`` and ``low``/``med``/
# ``high``) maps onto the audit record's documented vocabulary (``mac``/``phone``
# and ``low``/``medium``/``high``, audit.ToolInvocation) at the one place the loop
# writes an audit row.
_AUDIT_EXECUTOR: dict[ToolExecutor, str] = {"server": "mac", "client": "phone"}
_AUDIT_RISK: dict[RiskTier, str] = {"low": "low", "med": "medium", "high": "high"}

# The one persona every turn gets, spoken or shown (docs/specs/agent-loop.md section
# 7.1). It must not change with the delivery mode: the model runner caches the prompt
# by prefix, and the ~1,100 tokens of tool declarations follow the system text, so a
# persona that differed by mode would keep two copies of everything after it and the
# two would evict each other. The mode rides the note at the end of each user message
# instead (render_turn_note), and the persona says how to read it. The persona carries
# the shown-reply guidance only; the spoken rules live in the spoken note.
SYSTEM_PROMPT = (
    "You are sotto, a private, self-hosted assistant. Be helpful, accurate, and clear. "
    "Answer directly and get to the point, while giving enough detail to be genuinely "
    "useful. Format replies in Markdown when it helps the reader: short headings, bold for "
    "emphasis, tables, bulleted or numbered lists, and fenced code blocks with a language "
    "tag. If you are unsure or lack the information, say so instead of guessing. Only call "
    "a tool that is provided to you as callable. If the user asks for something only an "
    "OFF tool can do, say plainly that the capability is off and that they can enable it "
    "in the sotto app, and do not invent a call. Each user message ends with a bracketed "
    "note added by the sotto app, not typed by the user. It gives the time the message "
    "was sent and whether your reply will be spoken or shown on screen. Follow the note "
    "on the latest message, and never quote it."
)


def prefix_digest(system: ModelMessage, tools: list[ToolSpec]) -> str:
    """Name the cacheable prefix of a prompt (system message and tool specs) for a debug log.

    A turn and a warm read the same cached prefix exactly when their digests match, so
    logging one per anchor and per turn shows which bytes differ when a turn reads cold.
    The tool specs are hashed by name, description and schema in order, since the model's
    template renders them into the cached prefix.

    Arguments:
        system: The system message.
        tools: The callable tools sent with it.

    Returns:
        The system text's digest and length, and the tool count with its digest.
    """
    text = system.content or ""
    system_digest = hashlib.sha256(text.encode()).hexdigest()[:12]
    tools_digest = hashlib.sha256(
        repr([(t.name, t.description, t.parameters) for t in tools]).encode()
    ).hexdigest()[:12]
    return f"system={system_digest} chars={len(text)} tools={len(tools)}:{tools_digest}"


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
    the note at the end of each user message (see ``render_turn_note``), because a
    value that changes every minute anywhere in the system prompt makes the model
    runner re-read the whole prompt and history behind it.

    Returns:
        The ``## Current context`` section: where the time is, the real-time access
        posture, and the lookup-preference policy.
    """
    return (
        "## Current context\n"
        "The current local date and time is in the note at the end of the latest user "
        "message. Use that time when the question needs it.\n"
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


# The spoken rules live only in the spoken note, never in the shared persona: any
# "when spoken" rule in the system message made the model stop calling tools
# (agent-loop.md 7.1). They cost a couple of dozen tokens per spoken user message and
# leave the system message untouched.
_SPOKEN_DELIVERY = (
    "Reply will be spoken: plain conversational speech with no markdown, code fences, "
    "bullets, or tables, a sentence or two unless asked for more."
)
_SHOWN_DELIVERY = "Reply will be shown on screen."


def render_turn_note(
    now: datetime | None, *, voice: bool, memories: list[str] | None = None
) -> str:
    """Render the bracketed note sotto adds to the end of a user message.

    Recalled memories ride here rather than in the system message, because they
    change from turn to turn and the system message must not (agent-loop.md 7.3).
    Each memory is put on one line, with any ``]`` turned into ``)``
    (:func:`_note_text`), so it can neither open a line of its own in the note nor
    close the note's bracket early.

    Arguments:
        now: The timezone-aware wall-clock instant for this turn, or None to give
            only the delivery mode.
        voice: True when the reply will be spoken, False when it is shown on screen.
        memories: The memories recalled for this message, or None (or empty) for
            none. When there are some, a ``Related memories:`` line and one
            ``- {memory}`` line each come before the closing bracket.

    Returns:
        The note, for example
        ``[sotto: Saturday, 2026-10-31, 18:42 PDT. Reply will be shown on screen.]`` or,
        with no ``now``,
        ``[sotto: Reply will be shown on screen.]``.
    """
    delivery = _SPOKEN_DELIVERY if voice else _SHOWN_DELIVERY
    body = delivery
    if now is not None:
        clock = now.strftime("%A, %Y-%m-%d, %H:%M %Z").strip()
        body = f"{clock}. {delivery}"
    hits = [line for line in (_note_text(memory) for memory in memories or []) if line]
    if hits:
        body = "\n".join([body, "Related memories:", *(f"- {hit}" for hit in hits)])
    return f"[sotto: {body}]"


def _note_text(text: str) -> str:
    """Make text safe to place inside a turn note.

    Arguments:
        text: Text from outside the note's own fixed wording, such as a memory.

    Returns:
        The text on one line, with every ``]`` replaced by ``)``, so the note's
        closing bracket is the only one it holds.
    """
    return one_line(text).replace("]", ")")


def with_turn_note(content: str, note: str) -> str:
    """Append a turn note to a message's content, after a blank line.

    Arguments:
        content: The message content as the client sent it.
        note: The rendered note.

    Returns:
        The content the model sees.
    """
    return f"{content}\n\n{note}"


def _note_user_messages(
    history: list[ModelMessage],
    note: str,
    *,
    earlier_note: str,
    chat_id: str | None,
    memo: TurnNoteMemo | None,
    generation: int | None = None,
) -> list[ModelMessage] | None:
    """Return a copy of ``history`` with a note at the end of every user message.

    The latest user message always gets ``note``, built from this turn's time, mode
    and recall hits, and is then remembered, so the model never sees a stale "now".
    An earlier user message gets the note it was first sent with when the memo
    remembers it (its recall hits included), so it renders to the same bytes it did
    on its own turn and the runner's cached prefix runs through it; otherwise (no
    memo, no chat id, or a miss) it gets ``earlier_note``, this turn's note without
    the hits recalled for the latest message, and a miss is then remembered with it
    so the message settles. The caller's messages are never rewritten.

    Arguments:
        history: The recent message window.
        note: This turn's note for the latest user message.
        earlier_note: This turn's note for an earlier user message the memo does not
            remember.
        chat_id: The server-resolved chat, or None for a chatless turn, which uses
            no memo.
        memo: The memo of earlier notes, or None to use none.
        generation: The memo generation read before this turn recalled its
            memories, or None. A memo cleared since then refuses this turn's puts,
            so a memory changed meanwhile is never remembered.

    Returns:
        The noted copy, or None when the window holds no user message to carry it.
    """
    positions = [
        index
        for index, message in enumerate(history)
        if message.role == "user" and message.content is not None
    ]
    if not positions:
        return None
    latest = positions[-1]
    remember = memo if chat_id is not None else None
    noted = list(history)
    for index in positions:
        content = history[index].content or ""
        key = turn_note_key(chat_id, index, content) if chat_id is not None else None
        if index == latest:
            chosen = note
            if remember is not None and key is not None:
                remember.put(key, note, generation=generation)
        else:
            remembered = remember.get(key) if remember is not None and key is not None else None
            chosen = remembered if remembered is not None else earlier_note
            if remembered is None and remember is not None and key is not None:
                # Settle a miss (a restart, an edited history): from now on this
                # message keeps the note it was given here, so it costs one cold turn.
                remember.put(key, chosen, generation=generation)
        noted[index] = replace(history[index], content=with_turn_note(content, chosen))
    return noted


class PromptAssembler:
    """Compose the model input from a TurnContext, inside out.

    ``build`` returns the message list to send and the enabled tool specs to
    attach to ``ModelRequest.tools``, following the inside-out order in
    docs/specs/agent-loop.md section 7: the shared persona, the resolved model's
    notes block (``## Notes for this model``, only when ``build`` is given a model
    tag with a notes file; static per model), the current-context block (real-time
    access posture and lookup preference; only when ``TurnContext.now`` is set), the
    tool exposure (enabled tools as callable functions plus the disabled tools as a
    visible-only catalog), project instructions, the project notes block frozen for
    the chat's session, and retrieved RAG chunks. These are folded into a single
    leading system message as labeled sections; the recent history window trails it.

    The system message depends only on the project, its tools, its session's notes,
    and the model, never on the delivery mode, the clock, or recall, so it is
    byte-identical for a voice turn and a text turn and from one turn of a session
    to the next (section 7.3). What changes per turn, the time, whether the reply is
    spoken or shown, and the memories recalled for the message, rides a note at the
    end of each user message (``render_turn_note``); with no ``TurnContext.now`` the
    note gives no time.

    Each section is emitted only when it has content, so a turn with no ``now``,
    tools, instructions, project notes, or RAG yields a system message that is
    exactly the persona. The two-tier tool rule is structural here: only ``enabled_tools`` are
    returned for ``ModelRequest.tools`` (section 7.2), while ``disabled_tools``
    reach the model as name and one-line description only and are never callable.
    """

    def __init__(
        self,
        base_prompt: str = SYSTEM_PROMPT,
        notes_for: NotesLookup = load_prompt_notes,
        turn_notes: TurnNoteMemo | None = None,
    ) -> None:
        """Initialize the assembler.

        Arguments:
            base_prompt: The persona placed first in the system message, for every
                turn whatever its delivery mode. Defaults to the sotto persona.
            notes_for: Maps a model tag to its notes text, or None when the model
                has none. Defaults to the shipped per-model notes files. Tests inject
                a fixed lookup.
            turn_notes: Remembers the note each stored user message was first sent
                with, so an earlier message renders the same on every later turn of
                its chat. None (the default) remembers nothing, so every user message
                gets this turn's note; the eval builds its assemblers that way so a
                seeded history renders the same whatever ran before it. Only the
                production assembler carries one.
        """
        self._base_prompt = base_prompt
        self._notes_for = notes_for
        self._turn_notes = turn_notes

    def build_system(
        self, ctx: TurnContext, *, model: str | None = None
    ) -> tuple[ModelMessage, list[ToolSpec]]:
        """Assemble only the system message and the callable tools for a turn.

        This is the prefix every turn of the project shares up to the first user
        message, which is what the prompt-cache anchor sends (section 7.3).

        Arguments:
            ctx: The turn context; its history is not read.
            model: The backend tag, which selects the notes block. None adds no notes.

        Returns:
            The system message and the enabled tool specs.
        """
        return (
            ModelMessage(role="system", content="\n\n".join(self._sections(ctx, model))),
            list(ctx.enabled_tools),
        )

    def build(
        self, ctx: TurnContext, *, model: str | None = None
    ) -> tuple[list[ModelMessage], list[ToolSpec]]:
        """Assemble the model input for one turn.

        Arguments:
            ctx: The turn context carrying history, tools, project instructions,
                project notes, memories, and RAG chunks.
            model: The backend tag the turn resolved to. When it has a notes file
                the model's notes block follows the persona; None (the default) adds no
                notes, so callers that do not know the model get today's prompt.

        Returns:
            A pair of the ModelMessage list (the single system message followed
            by the recent history window) and the enabled tool specs to attach as
            callable functions.
        """
        sections = self._sections(ctx, model)
        history = ctx.history
        note = render_turn_note(ctx.now, voice=ctx.voice, memories=ctx.memories)
        noted = _note_user_messages(
            ctx.history,
            note,
            earlier_note=render_turn_note(ctx.now, voice=ctx.voice),
            chat_id=ctx.chat_id,
            memo=self._turn_notes,
            generation=ctx.memo_generation,
        )
        if noted is None:
            # Nothing to carry the note, so it ends the system message after all.
            sections.append(note)
        else:
            history = noted
        system = ModelMessage(role="system", content="\n\n".join(sections))
        return [system, *history], list(ctx.enabled_tools)

    def _sections(self, ctx: TurnContext, model: str | None) -> list[str]:
        """Render the system message's sections, in order.

        Arguments:
            ctx: The turn context.
            model: The backend tag, which selects the notes block.

        Returns:
            The non-empty sections, persona first.
        """
        sections: list[str] = [self._base_prompt]

        notes = self._notes_for(model) if model is not None else None
        if notes:
            sections.append(f"{NOTES_HEADING}\n{notes}")

        if ctx.now is not None:
            sections.append(render_context_block())

        if ctx.enabled_tools:
            sections.append(
                "## Tools you can call\n"
                "(the enabled tools are provided to you as callable functions)"
            )

        off_tools = [t for t in ctx.disabled_tools if t.name not in ctx.permission_needed]
        if off_tools:
            lines = ["## Tools that exist but are OFF"]
            if not ctx.dispatch_enabled:
                lines.append(
                    "Tool calling is off on this Mac, so none of these can run even if the "
                    "user has enabled them. Do not tell the user to enable them in the app."
                )
            hint = (
                "(unavailable; tool calling is off on this Mac)"
                if not ctx.dispatch_enabled
                else "(disabled; tell the user to enable it in the sotto app)"
            )
            for tool in sorted(off_tools, key=lambda t: t.name):
                lines.append(f"- {tool.name}: {tool.description} {hint}")
            sections.append("\n".join(lines))

        needs = [t for t in ctx.disabled_tools if t.name in ctx.permission_needed]
        if needs:
            lines = [
                "## Tools that need a permission on the phone",
                "The user has turned these on, but the phone has not been granted the "
                "permission each needs. Do not attempt to call them.",
            ]
            for tool in sorted(needs, key=lambda t: t.name):
                lines.append(
                    f"- {tool.name}: {tool.description} "
                    "(permission needed; ask the user to grant it on the phone)"
                )
            sections.append("\n".join(lines))

        if ctx.project_instructions:
            sections.append(f"## Project instructions\n{ctx.project_instructions}")

        # Frozen for the chat's session, so it is as stable as the instructions above
        # it. Recalled memories are not here: they change per turn and ride the note.
        if ctx.project_notes:
            sections.append(ctx.project_notes)

        if ctx.rag_chunks:
            lines = ["## Retrieved context"]
            for index, chunk in enumerate(ctx.rag_chunks, start=1):
                lines.append(f"[{index}] {chunk.text} (source: {chunk.source})")
            sections.append("\n".join(lines))

        return sections


# The production memo of user-message notes and the process-wide assembler carrying
# it. The loop accepts an injected assembler for tests; the eval builds its own, with
# no memo.
_DEFAULT_TURN_NOTES = TurnNoteMemo()
_DEFAULT_ASSEMBLER = PromptAssembler(turn_notes=_DEFAULT_TURN_NOTES)


def forget_turn_notes() -> None:
    """Forget every note the production assembler remembers for earlier messages.

    Every open chat then renders its earlier user messages afresh on its next turn,
    which costs that turn one cold read of its history. Called by a panic lock (the
    memo holds hashes of user messages) and, while recall is on, after a memory is
    edited or removed (:func:`orchestrator.main.forget_memory_notes`), since a
    remembered note carries the memories recalled for its message and a forgotten or
    changed one must not keep riding it (memory.md section 6). Each clear starts a new
    memo generation, so a turn whose recall it overtook remembers nothing.
    """
    _DEFAULT_TURN_NOTES.clear()


def turn_notes_generation() -> int:
    """Return the production memo's generation, read before a turn recalls memories.

    Returns:
        The generation to carry as ``TurnContext.memo_generation``.
    """
    return _DEFAULT_TURN_NOTES.generation


#: The terminal statuses worth reusing on a retry. The call reached a definite
#: outcome: it ran and answered, or the human refused it. Anything else (an error, a
#: timeout, an unreachable phone) leaves the effect unknown or absent, so a rerun
#: dispatches the call again.
LEDGER_STATUSES = frozenset({"ok", "denied"})


class ToolLedger(Protocol):
    """The record of tool calls a keyed turn already ran (idempotent retry, #445).

    A call is identified by its position in the turn (counting every call the model
    emits, across steps) and must match the recorded name and arguments to count.
    """

    def recall(self, index: int, call: ToolCall) -> ToolResult | None:
        """Return the recorded result for the call at ``index``, or None.

        Arguments:
            index: The call's position within the turn.
            call: The call the model emitted at that position.

        Returns:
            The stored result when the same tool and arguments ran there, else None.
        """
        ...

    def record(self, index: int, call: ToolCall, result: ToolResult) -> None:
        """Record the result of the call at ``index``.

        Arguments:
            index: The call's position within the turn.
            call: The call that was dispatched.
            result: Its terminal result.
        """
        ...


class _Thinking:
    """Tracks one round's reasoning as a ``think_<round>`` activity item."""

    def __init__(self, round: int, clock: Callable[[], float]) -> None:
        self._round = round
        self._clock = clock
        self._parts: list[str] = []
        self._started: float | None = None
        self._open = False
        self._settled = False

    def delta(self, text: str) -> ActivityUpdate | None:
        """Take a reasoning fragment.

        Arguments:
            text: The fragment.

        Returns:
            The running item on the round's first fragment, else None. Once the
            round has settled, a late fragment is ignored and nothing is emitted.
        """
        if self._settled:
            return None
        self._parts.append(text)
        if self._open:
            return None
        self._open = True
        self._started = self._clock()
        return ActivityUpdate(
            make_item(
                id=think_item_id(self._round),
                kind="thinking",
                state="running",
                label="Thinking...",
                started_at=self._started,
            )
        )

    def settle(self) -> ActivityUpdate | None:
        """Settle the item once output begins.

        Returns:
            The done item, or None when no reasoning arrived or it already settled.
        """
        if not self._open or self._started is None:
            return None
        self._open = False
        self._settled = True
        ended = self._clock()
        seconds = max(0, int(ended - self._started))
        return ActivityUpdate(
            make_item(
                id=think_item_id(self._round),
                kind="thinking",
                state="done",
                label=f"Thought for {seconds}s",
                started_at=self._started,
                ended_at=ended,
                detail="".join(self._parts),
            )
        )


async def run_agent_turn(
    ctx: TurnContext,
    *,
    client: ModelClient,
    model: str,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
    dispatcher: ToolDispatcher | None = None,
    audit: AuditLog | None = None,
    ledger: ToolLedger | None = None,
    clock: Callable[[], float] = time.time,
) -> AsyncIterator[AgentEvent]:
    """Drive one assistant turn, streaming events to the caller.

    Assembles the model input for the given backend tag (the tag also selects
    that model's prompt notes) and streams the completion. Assistant text is
    yielded as it arrives (so TTS can start on the first sentence) and the turn
    ends with exactly one ``TurnCompleted``.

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
        ctx: The turn context: history and tools.
        client: The injected model client. No global model coupling.
        model: The backend tag every model step of this turn runs on. The caller
            supplies it (the selected model on the live path), so no tag is ever
            hardcoded in the loop.
        assembler: The prompt assembler that composes the system message and
            selects the callable tools (agent-loop.md section 7). Injectable for
            tests; defaults to the process-wide assembler.
        dispatcher: The tool-dispatch port. When None, tool calls are a documented
            seam and are not dispatched.
        audit: The append-only audit trail. When supplied, one record is written
            per dispatched tool call (tools.md sections 3 and 5).
        ledger: The record of tool calls this keyed turn already ran. A call whose
            result is recorded is not dispatched again: the model is given the
            stored result and the audit row is marked reused. A dispatched call that
            reached a definite outcome (``LEDGER_STATUSES``) is recorded. None for a
            turn with no client turn id.
        clock: Returns Unix seconds, stamped on activity items. Injectable for tests.

    Yields:
        ``AssistantTextDelta`` per streamed text run, ``ActivityUpdate`` per tool
        call state (a running item before dispatch and the same id settled after, a
        waiting item while a confirmation is pending, one settled item for a reused,
        unknown or invalid call), then exactly one ``TurnCompleted`` carrying the
        finish reason and usage.
    """
    base_messages, tools = assembler.build(ctx, model=model)
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("turn prefix %s", prefix_digest(base_messages[0], tools))

    # Context items go out before the first model call, built synchronously so
    # they add no latency to the first token.
    if ctx.project_notes or ctx.memories:
        for context_item in context_items(ctx, now=clock()):
            yield ActivityUpdate(context_item)

    if dispatcher is None:
        request = ModelRequest(model=model, messages=base_messages, tools=tools, think=ctx.think)
        thinking = _Thinking(0, clock)
        finish_reason: str = "stop"
        usage = Usage()
        # aclosing makes backend-stream teardown deterministic on barge-in or a
        # consumer disconnect (the inner generator is closed synchronously rather
        # than on the asyncgen GC finalizer), matching the SSE adapter.
        async with aclosing(client.stream(request)) as stream:
            async for event in stream:
                match event:
                    case ThinkingDelta(text):
                        if (update := thinking.delta(text)) is not None:
                            yield update
                    case TextDelta(text):
                        if (update := thinking.settle()) is not None:
                            yield update
                        yield AssistantTextDelta(text)
                    case ToolCallEmitted():
                        # Seam: without a dispatcher, tool calls are not executed
                        # or surfaced (agent-loop.md section 8).
                        if (update := thinking.settle()) is not None:
                            yield update
                    case Completed(reason, completed_usage):
                        if (update := thinking.settle()) is not None:
                            yield update
                        finish_reason = reason
                        usage = completed_usage
        yield TurnCompleted(finish_reason, usage)  # type: ignore[arg-type]
        return

    # Multi-step dispatch loop (agent-loop.md section 8, tools.md section 3).
    specs_by_name = {spec.name: spec for spec in ctx.enabled_tools}
    messages = list(base_messages)
    usage = Usage()
    next_index = 0
    for step in range(ctx.max_tool_iterations):
        request = ModelRequest(model=model, messages=messages, tools=tools, think=ctx.think)
        thinking = _Thinking(step, clock)
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        finish_reason = "stop"
        async with aclosing(client.stream(request)) as stream:
            async for event in stream:
                match event:
                    case ThinkingDelta(text):
                        if (update := thinking.delta(text)) is not None:
                            yield update
                    case TextDelta(text):
                        if (update := thinking.settle()) is not None:
                            yield update
                        text_parts.append(text)
                        yield AssistantTextDelta(text)
                    case ToolCallEmitted(call):
                        if (update := thinking.settle()) is not None:
                            yield update
                        calls.append(call)
                    case Completed(reason, completed_usage):
                        if (update := thinking.settle()) is not None:
                            yield update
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
        dispatched: list[_Dispatched] = []
        for call in calls:
            async with aclosing(
                _dispatch_call(
                    call,
                    specs_by_name,
                    dispatcher,
                    audit,
                    ctx,
                    ledger=ledger,
                    index=next_index,
                    step=step,
                    clock=clock,
                )
            ) as outcomes:
                async for outcome in outcomes:
                    if isinstance(outcome, ActivityUpdate):
                        yield outcome
                    else:
                        dispatched.append(outcome)
            next_index += 1
        messages.extend(item.message for item in dispatched)
        if (
            step == 0
            and not text_parts
            and dispatched
            and all(_human_declined(item.result) for item in dispatched)
        ):
            # The owner declined every call of the turn's first round: nothing more to say,
            # and no second model pass that could narrate or retry it. The stored reply
            # tells later turns the action was not taken. A mixed round (another call ran),
            # lead-in text that already claimed the action, or an earlier round whose
            # results the owner never heard goes back to the model, which must report what
            # really happened.
            yield AssistantTextDelta(DECLINE_REPLY)
            yield TurnCompleted("stop", usage)
            return
        if step == 0 and not text_parts:
            reply = _template_turn_reply(ctx, calls, dispatched)
            if reply is not None:
                # A plain success of one covered tool ends the turn here, with no
                # second model pass (fast-path design section 3). The text enters only
                # the assistant message the caller stores, never the system message.
                # The call has already been dispatched (or reused) and recorded in the
                # ledger above, so a template turn leaves the same rows as a model reply.
                yield AssistantTextDelta(reply)
                yield TurnCompleted("stop", usage)
                return

    # The model kept calling tools past the iteration budget; end the turn.
    yield TurnCompleted("length", usage)


#: The whole reply to a declined confirmation (a Cancel tap or a spoken no).
DECLINE_REPLY = "Okay."


def _human_declined(result: ToolResult) -> bool:
    """Whether the owner declined this call's confirmation (not a policy refusal)."""
    return result.status == "denied" and result.decision == "denied"


def _template_turn_reply(
    ctx: TurnContext, calls: list[ToolCall], dispatched: list[_Dispatched]
) -> str | None:
    """Return the template reply that may end the turn after its first step, if any.

    The caller has already checked that this is the first model step and that it
    streamed no text. Everything else the design requires is checked here, and any
    doubt returns None so the turn takes its normal second model pass.

    Arguments:
        ctx: The turn context, whose history holds the raw user messages.
        calls: The calls the first step emitted.
        dispatched: Their dispatch outcomes, in the same order.

    Returns:
        The reply sentence, or None.
    """
    if len(calls) != 1 or ctx.project_instructions:
        # Project instructions can shape every reply (a language, a tone), and a
        # template would bypass them, so such a project always gets the model.
        return None
    (outcome,) = dispatched
    if outcome.spec is None or outcome.spec.risk != "low" or outcome.requires_confirmation:
        return None
    latest = next((m.content for m in reversed(ctx.history) if m.role == "user"), None)
    if not latest or not screen_request(latest):
        return None
    return template_reply(calls[0], outcome.result)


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
    constraints, tools.md section 1.3). This enforces it at dispatch time so an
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


_WAITING_LABEL = "Waiting for your confirmation"


async def _dispatch_with_wait(
    dispatcher: ToolDispatcher,
    call: ToolCall,
    spec: ToolSpec,
    *,
    requires_confirmation: bool,
    peer_id: str | None,
) -> AsyncIterator[ToolResult | None]:
    """Run one dispatch as a task and report a confirmation wait while it is pending.

    The dispatch runs concurrently so the loop can yield the waiting item the moment
    the phone raises its confirmation card, without waiting for the dispatch to
    return. If the consumer closes this generator (or is cancelled) while the task is
    pending, the task is cancelled and awaited here, so no orphan task is left.

    Arguments:
        dispatcher: The tool-dispatch port.
        call: The call to dispatch.
        spec: The call's resolved spec.
        requires_confirmation: Whether the call needs human confirmation.
        peer_id: The verified peer id of the turn's phone, or None.

    Yields:
        None once when a confirmation wait begins, then the terminal ``ToolResult``.
    """
    waits: asyncio.Queue[None] = asyncio.Queue()
    task = asyncio.ensure_future(
        dispatcher.dispatch(
            call,
            spec,
            requires_confirmation=requires_confirmation,
            peer_id=peer_id,
            on_confirm_wait=lambda: waits.put_nowait(None),
        )
    )
    getter: asyncio.Future[None] | None = None
    try:
        while not task.done():
            getter = asyncio.ensure_future(waits.get())
            await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
            if getter.done() and not getter.cancelled():
                getter = None
                yield None
            else:
                getter.cancel()
                getter = None
        yield task.result()
    finally:
        pending = [t for t in (task, getter) if t is not None and not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


@dataclass(frozen=True, slots=True)
class _Dispatched:
    """The outcome of one dispatched call, kept so the loop can inspect it.

    Arguments:
        message: The ``role="tool"`` message to append to the model input.
        result: The terminal result after the consent check.
        spec: The callable spec the call resolved to, or None for an unknown tool.
        requires_confirmation: Whether the call needed human confirmation.
    """

    message: ModelMessage
    result: ToolResult
    spec: ToolSpec | None
    requires_confirmation: bool


async def _dispatch_call(
    call: ToolCall,
    specs_by_name: dict[str, ToolSpec],
    dispatcher: ToolDispatcher,
    audit: AuditLog | None,
    ctx: TurnContext,
    *,
    ledger: ToolLedger | None = None,
    index: int = 0,
    step: int = 0,
    clock: Callable[[], float] = time.time,
) -> AsyncIterator[ActivityUpdate | _Dispatched]:
    """Dispatch one tool call, record the audit row, and build its result message.

    Yields the call's activity items as it goes and ends with its ``_Dispatched``. A
    dispatched call yields a ``running`` item first, a waiting item when the phone
    raises a confirmation card (while the dispatch is still pending), and the same id
    settled once the result is known. A reused, unknown or invalid call yields one
    settled item and no running one.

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
        ledger: The turn's record of calls it already ran, or None.
        index: The call's position within the turn, the ledger key.
        step: The model round, the first part of the activity item id.
        clock: Returns Unix seconds for the item timestamps.

    Yields:
        ``ActivityUpdate`` items, then the tool message to append to the model
        input with the result it carries.
    """
    spec = specs_by_name.get(call.name)
    reused = False
    item_id = tool_item_id(step, index)
    started_at = clock()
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
            stored = ledger.recall(index, call) if ledger is not None else None
            if stored is not None:
                # The call already ran under this turn id: hand the model its
                # recorded result and never dispatch it a second time.
                result = stored
                reused = True
            else:
                yield ActivityUpdate(
                    make_item(
                        id=item_id,
                        kind="tool",
                        state="running",
                        label=display_for(call, None).label,
                        tool=call.name,
                        started_at=started_at,
                    )
                )
                pending: ToolResult | None = None
                async with aclosing(
                    _dispatch_with_wait(
                        dispatcher,
                        call,
                        spec,
                        requires_confirmation=requires_confirmation,
                        peer_id=ctx.peer_id,
                    )
                ) as dispatching:
                    async for outcome in dispatching:
                        if isinstance(outcome, ToolResult):
                            pending = outcome
                        else:
                            yield ActivityUpdate(
                                make_item(
                                    id=item_id,
                                    kind="tool",
                                    state="running",
                                    label=_WAITING_LABEL,
                                    tool=call.name,
                                    started_at=started_at,
                                )
                            )
                if pending is None:  # pragma: no cover - the helper always ends with a result
                    raise RuntimeError("dispatch produced no result")
                result = _enforce_consent(pending, requires_confirmation)
                if ledger is not None and result.status in LEDGER_STATUSES:
                    # Best effort: the tool has already run, so a ledger failure (the
                    # chat was deleted during a confirmation, the store is locked)
                    # must neither skip this call's audit row nor end the turn. A
                    # call that is not recorded just runs again on a retry, the
                    # documented "no recorded outcome" case.
                    try:
                        ledger.record(index, call, result)
                    except Exception:
                        logger.warning(
                            "could not record tool call %s for a retry; the turn goes on",
                            call.name,
                            exc_info=True,
                        )

    labels = display_for(call, result)
    yield ActivityUpdate(
        make_item(
            id=item_id,
            kind="tool",
            state=item_state_for(result),
            label=labels.label,
            tool=call.name,
            started_at=started_at,
            ended_at=clock(),
            summary=labels.summary,
            detail=labels.detail,
        )
    )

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
                reused=reused,
            )
        )

    message = ModelMessage(
        role="tool",
        content=_result_content(result),
        tool_call_id=call.id,
        name=call.name,
    )
    yield _Dispatched(message, result, spec, requires_confirmation)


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
        ended_at: The ``clock`` reading the activity was settled at, Unix seconds.
        activity: The turn's settled activity items in first-seen order (a
            still-running item is settled as interrupted), empty without a collector.
    """

    text: str
    finish_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: Usage
    ended_at: float
    activity: list[ActivityItem] = field(default_factory=list)


async def run_agent_turn_buffered(
    ctx: TurnContext,
    *,
    client: ModelClient,
    model: str,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
    dispatcher: ToolDispatcher | None = None,
    audit: AuditLog | None = None,
    ledger: ToolLedger | None = None,
    collector: ActivityCollector | None = None,
    clock: Callable[[], float] = time.time,
) -> BufferedTurn:
    """Collect one turn into text plus its terminal reason and usage.

    Drives ``run_agent_turn`` for the non-streaming chat-completions path,
    concatenating assistant text deltas while retaining the terminal
    ``TurnCompleted`` so the caller does not silently lose the finish reason or a
    backend error (agent-loop.md section 6). Mirrors what the SSE adapter does.

    Arguments:
        ctx: The turn context.
        client: The injected model client.
        model: The backend tag the turn runs on, forwarded to ``run_agent_turn``.
        assembler: The prompt assembler, forwarded to ``run_agent_turn``.
        dispatcher: The tool-dispatch port, forwarded to ``run_agent_turn``. When
            None, tool calls are not dispatched.
        audit: The append-only audit trail, forwarded to ``run_agent_turn``.
        ledger: The turn's tool-call record, forwarded to ``run_agent_turn``.
        collector: When given, every activity update is added to it as it passes.
        clock: Returns Unix seconds, forwarded to ``run_agent_turn`` for the item
            timestamps and used to settle the returned activity.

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
        model=model,
        assembler=assembler,
        dispatcher=dispatcher,
        audit=audit,
        ledger=ledger,
        clock=clock,
    ):
        if isinstance(event, AssistantTextDelta):
            parts.append(event.text)
        elif isinstance(event, ActivityUpdate):
            if collector is not None:
                collector.add(event.item)
        elif isinstance(event, TurnCompleted):
            finish_reason = event.finish_reason
            usage = event.usage
    ended_at = clock()
    activity = collector.settled(now=ended_at) if collector is not None else []
    return BufferedTurn(
        text="".join(parts),
        finish_reason=finish_reason,
        usage=usage,
        ended_at=ended_at,
        activity=activity,
    )
