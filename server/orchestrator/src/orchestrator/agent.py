"""The single-turn agent loop.

This module drives one assistant turn against an injected ModelClient and an
injected ModelRouter. It routes the turn to a model tier, assembles the model
input inside-out, streams the completion, and yields normalized AgentEvents to
the caller (the SSE adapter, or the buffered shim used by the non-streaming
endpoint). The backend and the router are injected, so the loop never couples to
Ollama, httpx, or a GPU and runs deterministically in tests against the scripted
fakes in orchestrator.model.testing.

Scope of this slice (docs/specs/agent-loop.md sections 5, 6, 7): tier routing via
the injected ModelRouter (including the edge-to-fast switchover of section 5), a
single streaming model step, and minimal inside-out prompt assembly (the base
system prompt plus the recent history window). The multi-step tool-dispatch loop
(section 8), the full PromptAssembler (tools as functions, the disabled-tool
catalog, project instructions, memory, RAG), and the SSE wire adapter are
separate slices; their seams are marked below.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Literal

from orchestrator.model.router import ModelRouter
from orchestrator.model.types import (
    AgentEvent,
    AssistantTextDelta,
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ToolCallEmitted,
    ToolSpec,
    TurnCompleted,
    TurnContext,
)
from orchestrator.schemas import Usage

# The base persona. It MUST carry the speech constraint because the same text is
# spoken by TTS downstream (docs/specs/agent-loop.md section 7.1).
BASE_SYSTEM_PROMPT = (
    "You are SOTTO, a private self-hosted assistant. Reply in plain speech only, "
    "no markdown, no code fences, no bullet characters, since your reply may be "
    "read aloud. Be brief and direct. Only call a tool that is provided to you as "
    "callable. If the user asks for something only an OFF tool can do, say plainly "
    "that the capability is off and that they can enable it in the SOTTO app, and "
    "do not invent a call."
)


class PromptAssembler:
    """Compose the model input from a TurnContext, inside out.

    ``build`` returns the message list to send and the enabled tool specs to
    attach to ``ModelRequest.tools``, following the inside-out order in
    docs/specs/agent-loop.md section 7: base persona, the tool exposure (enabled
    tools as callable functions plus the disabled tools as a visible-only
    catalog), project instructions, global memories, and retrieved RAG chunks.
    Blocks 1 through 5 are folded into a single leading system message as labeled
    sections; the recent history window (block 6) trails it.

    Each section is emitted only when it has content, so a turn with no tools,
    instructions, memory, or RAG yields a system message that is exactly the base
    prompt. The two-tier tool rule is structural here: only ``enabled_tools`` are
    returned for ``ModelRequest.tools`` (section 7.2), while ``disabled_tools``
    reach the model as name and one-line description only and are never callable.
    """

    def __init__(self, base_prompt: str = BASE_SYSTEM_PROMPT) -> None:
        """Initialize the assembler.

        Arguments:
            base_prompt: The base persona and rules placed first in the system
                message. Defaults to the SOTTO base prompt.
        """
        self._base_prompt = base_prompt

    def build(self, ctx: TurnContext) -> tuple[list[ModelMessage], list[ToolSpec]]:
        """Assemble the model input for one turn.

        Arguments:
            ctx: The turn context carrying history, tools, project instructions,
                memories, and RAG chunks.

        Returns:
            A pair of the ModelMessage list (the single system message followed
            by the recent history window) and the enabled tool specs to attach as
            callable functions.
        """
        sections: list[str] = [self._base_prompt]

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
        return [system, *ctx.history], list(ctx.enabled_tools)


# Process-wide default assembler. The loop accepts an injected one for tests; this
# is the production instance carrying the base persona.
_DEFAULT_ASSEMBLER = PromptAssembler()


async def run_agent_turn(
    ctx: TurnContext,
    *,
    client: ModelClient,
    router: ModelRouter,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
) -> AsyncIterator[AgentEvent]:
    """Drive one assistant turn, streaming events to the caller.

    Routes the turn to a tier via the injected router, resolves the tier to a
    backend tag, assembles the model input, and streams a single completion.
    Assistant text is yielded as it arrives (so TTS can start on the first
    sentence) and the turn ends with exactly one ``TurnCompleted``.

    Tier routing runs through ``router.choose``, which honors an explicit
    ``tier_override`` and switches an ``edge`` override over to ``fast`` with a
    logged warning: the on-device E4B tier is the phone's offline fallback and is
    never served live by the orchestrator (agent-loop.md section 5). The
    switchover is transparent to the caller; the turn completes normally.

    Seam for later slices: this is a single model step. The multi-step
    tool-dispatch loop (assistant text, then dispatch server tools and re-query,
    or surface client tools and stop) is specified in agent-loop.md section 8 and
    lands in a later issue. Until then any emitted tool call is neither executed
    nor surfaced, so a tool-only turn yields no assistant text.

    Arguments:
        ctx: The turn context: history, tools, and an optional tier override.
        client: The injected model client. No global model coupling.
        router: The injected tier router. The only place that maps a tier to a
            backend tag, so tags are never hardcoded in the loop.
        assembler: The prompt assembler that composes the system message and
            selects the callable tools (agent-loop.md section 7). Injectable for
            tests; defaults to the process-wide assembler.

    Yields:
        ``AssistantTextDelta`` per streamed text run, then exactly one
        ``TurnCompleted`` carrying the finish reason and usage.
    """
    tier = router.choose(ctx)
    messages, tools = assembler.build(ctx)
    request = ModelRequest(
        model=router.resolve(tier),
        messages=messages,
        tools=tools,
    )

    finish_reason: str = "stop"
    usage = Usage()
    # aclosing makes backend-stream teardown deterministic on barge-in or a
    # consumer disconnect (the inner generator is closed synchronously rather than
    # on the asyncgen GC finalizer), matching the SSE adapter (agent-loop.md 8.1).
    async with aclosing(client.stream(request)) as stream:
        async for event in stream:
            match event:
                case TextDelta(text):
                    yield AssistantTextDelta(text)
                case ToolCallEmitted():
                    # Seam: tool dispatch and the multi-step iteration loop land in
                    # a later slice (agent-loop.md section 8). Not executed/surfaced.
                    continue
                case Completed(reason, completed_usage):
                    finish_reason = reason
                    usage = completed_usage

    yield TurnCompleted(finish_reason, usage)  # type: ignore[arg-type]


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

    Returns:
        A ``BufferedTurn`` with the reply text (empty when the turn produced only
        tool calls), the terminal finish reason, and usage.
    """
    parts: list[str] = []
    finish_reason: Literal["stop", "tool_calls", "length", "error"] = "error"
    usage = Usage()
    async for event in run_agent_turn(ctx, client=client, router=router, assembler=assembler):
        if isinstance(event, AssistantTextDelta):
            parts.append(event.text)
        elif isinstance(event, TurnCompleted):
            finish_reason = event.finish_reason
            usage = event.usage
    return BufferedTurn(text="".join(parts), finish_reason=finish_reason, usage=usage)
