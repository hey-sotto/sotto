# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The Server-Sent Events wire adapter for chat completions.

This is the seam marked in ``agent.py``: it converts the agent loop's normalized
``AgentEvent`` stream into the exact ``chat.completion.chunk`` SSE wire shape from
docs/specs/api.md section 8. The adapter owns framing only; it knows nothing about
HTTP, FastAPI, or the model backend, so it is unit-testable against any async
iterator of events.

The emitted sequence is the conformance-mandated five steps (api.md section 8.3):

1. A role-first chunk whose delta announces ``{"role": "assistant"}``.
2. Zero or more content chunks, each ``{"content": "<fragment>"}``. Concatenated,
   the fragments are the full assistant reply. Zero or more ``sotto.activity``
   events (not chunk-shaped) may be interleaved with them, never before the
   role-first chunk or after the terminal chunk.
3. Exactly one terminal chunk with an empty delta and a non-null ``finish_reason``.
4. An optional usage-only chunk (``choices: []``) when ``include_usage`` is set.
5. The literal sentinel ``data: [DONE]``.

Cancellation safety: the adapter wraps the event source in ``contextlib.aclosing``,
so abandoning the stream (a client disconnect) promptly closes the underlying
``ModelClient`` stream and tears down the backend connection. An aborted turn is
never reported complete, so ``on_complete`` (persistence) does not run on a partial.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing

from orchestrator.activity import ActivityCollector, activity_event
from orchestrator.model.types import (
    ActivityUpdate,
    AgentEvent,
    AssistantTextDelta,
    TurnCompleted,
)
from orchestrator.schemas import Usage

logger = logging.getLogger(__name__)

# The terminal sentinel event. ``[DONE]`` is the raw six-character string, not
# JSON (api.md section 8.2). Its presence is the definitive "stream completed"
# signal; a stream that ends without it is a failed turn.
DONE_SENTINEL = "data: [DONE]\n\n"

type OnComplete = Callable[[str, str, Usage], None]

# Given the full assistant reply, produce the out-of-band turn artifact to emit on
# the stream (memory.md section 7), or None to emit nothing. Awaited because
# building it may call the model (memory capture). Runs only on a successful turn.
type OnCapture = Callable[[str], Awaitable[dict[str, object] | None]]

# Given the full assistant reply, do best-effort work that must finish before the
# stream ends but emits nothing (titling a new chat, #396). Runs only on a
# successful turn, after the capture artifact and before [DONE].
type AfterReply = Callable[[str], Awaitable[None]]


def _error_event(message: str, *, type_: str, code: str) -> str:
    """Frame the mid-stream error envelope event (api.md section 9.2).

    Arguments:
        message: Human-readable explanation.
        type_: The OpenAI error type, for example ``upstream_error``.
        code: The stable machine code, for example ``model_backend_unavailable``.

    Returns:
        A framed ``data: {"error": {...}}`` SSE event string.
    """
    return _event({"error": {"message": message, "type": type_, "param": None, "code": code}})


def _event(payload: dict[str, object]) -> str:
    """Frame one chunk object as a single SSE ``data:`` event.

    Arguments:
        payload: The ``chat.completion.chunk`` object to serialize.

    Returns:
        A compact ``data: <json>\\n\\n`` SSE event string.
    """
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _chunk(
    *,
    completion_id: str,
    created: int,
    model: str,
    delta: dict[str, object] | None = None,
    finish_reason: str | None = None,
    choices_override: list[dict[str, object]] | None = None,
    usage: Usage | None = None,
) -> str:
    """Build one framed ``chat.completion.chunk`` event.

    Arguments:
        completion_id: The ``chatcmpl-<hex>`` id, identical across the response.
        created: Unix seconds, identical across the response.
        model: The served backend tag, identical across the response.
        delta: The delta object for the single choice, when present.
        finish_reason: The choice finish reason, null except on the terminal chunk.
        choices_override: Replaces the computed choices list (used for the
            usage-only chunk, which carries an empty choices list).
        usage: Token accounting, populated only on the usage-only chunk.

    Returns:
        The framed SSE event string.
    """
    if choices_override is not None:
        choices: list[dict[str, object]] = choices_override
    else:
        choices = [{"index": 0, "delta": delta or {}, "finish_reason": finish_reason}]
    payload: dict[str, object] = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": choices,
        "usage": usage.model_dump() if usage is not None else None,
    }
    return _event(payload)


async def sse_chat_stream(
    events: AsyncIterator[AgentEvent],
    *,
    completion_id: str,
    created: int,
    model: str,
    include_usage: bool = False,
    on_complete: OnComplete | None = None,
    on_capture: OnCapture | None = None,
    after_reply: AfterReply | None = None,
    collector: ActivityCollector | None = None,
) -> AsyncIterator[str]:
    """Adapt an agent event stream into the chat-completion SSE wire shape.

    Streams chunks as text arrives so the phone can begin TTS on the first
    sentence; it never buffers the whole completion before the first chunk.

    Arguments:
        events: The agent loop's event stream for one turn.
        completion_id: The ``chatcmpl-<hex>`` id shared by every chunk.
        created: Unix seconds shared by every chunk.
        model: The served backend tag echoed on every chunk.
        include_usage: When true, emit one usage-only chunk before ``[DONE]``.
        on_complete: Called once with the full reply text, finish reason, and
            usage after the model finishes generating and before the terminal
            chunk, so a fully generated turn is persisted even if the client
            drops at the very end. It is not called for an aborted turn.
        on_capture: Called once with the full reply text after a successful turn to
            build the out-of-band memory-capture artifact (memory.md section 7). A
            non-None result is framed as one ``data:`` event after the terminal (and
            optional usage) chunk and before ``[DONE]``; a stock OpenAI client
            ignores it (api.md section 8.4). It is not called for an aborted turn.
        after_reply: Awaited once with the full reply text after the terminal,
            usage, and capture events and before ``[DONE]``, for post-reply work a
            client should see the result of once the stream ends (the new chat's
            title, #396). It emits nothing, a failure in it is logged and never
            suppresses ``[DONE]``, and it is not called for an aborted turn.
        collector: When given, every activity update is added to it as it passes,
            so the settled items can be stored after the turn.

    Yields:
        Framed SSE event strings, ending with the ``[DONE]`` sentinel.
    """
    yield _chunk(
        completion_id=completion_id,
        created=created,
        model=model,
        delta={"role": "assistant"},
    )

    parts: list[str] = []
    finish_reason = "stop"
    usage = Usage()
    async with aclosing(events) as source:
        async for event in source:
            if isinstance(event, AssistantTextDelta):
                if event.text:
                    parts.append(event.text)
                    yield _chunk(
                        completion_id=completion_id,
                        created=created,
                        model=model,
                        delta={"content": event.text},
                    )
            elif isinstance(event, ActivityUpdate):
                if collector is not None:
                    collector.add(event.item)
                yield _event(activity_event(event.item))
            elif isinstance(event, TurnCompleted):
                finish_reason = event.finish_reason
                usage = event.usage
            # ClientToolCallRequested is not surfaced on the wire in this slice;
            # the tool-streaming contract lands with the tool-dispatch loop.

    # A non-success terminal reason means the backend failed mid-generation
    # (api.md section 9.2): emit the error envelope and close WITHOUT [DONE], so
    # the absence of the sentinel is the client's definitive failure signal. The
    # turn is not complete, so it is never persisted.
    if finish_reason == "error":
        yield _error_event(
            "model backend error during generation",
            type_="upstream_error",
            code="model_backend_unavailable",
        )
        return

    if on_complete is not None:
        on_complete("".join(parts), finish_reason, usage)

    yield _chunk(
        completion_id=completion_id,
        created=created,
        model=model,
        delta={},
        finish_reason=finish_reason,
    )

    if include_usage:
        yield _chunk(
            completion_id=completion_id,
            created=created,
            model=model,
            choices_override=[],
            usage=usage,
        )

    # The out-of-band capture artifact (memory.md section 7) trails the completion
    # and precedes [DONE], so the phone reads the proposals only after a clean turn.
    # Capture is best-effort: a hook that raises must never suppress the [DONE]
    # sentinel (whose absence is the client's definitive failure signal), so any
    # failure degrades to no artifact rather than aborting a delivered turn. A
    # cancellation (client disconnect) is a BaseException and still propagates.
    if on_capture is not None:
        try:
            artifact = await on_capture("".join(parts))
        except Exception:
            logger.warning("capture artifact hook failed; omitting it", exc_info=True)
            artifact = None
        if artifact is not None:
            yield _event(artifact)

    # Post-reply work (the new chat's title) runs here, after everything the client
    # renders and before [DONE], so a client that re-reads its chat list when the
    # stream ends sees the result. Best-effort like capture: a failure is logged and
    # [DONE] still follows. A cancellation still propagates.
    if after_reply is not None:
        try:
            await after_reply("".join(parts))
        except Exception:
            logger.warning("post-reply hook failed; finishing the stream", exc_info=True)

    yield DONE_SENTINEL
