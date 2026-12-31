# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Anchor the model runner's prompt cache at the system/user boundary.

Ollama's MLX runner cannot rewind its cache for a model with sliding-window layers
(Gemma 4) once the prompt is longer than the window. It can only resume from a
checkpoint, so a turn whose prompt departs somewhere no checkpoint exists re-reads all
~1,600 tokens (about 20 s on the mini). Every real turn of a project departs from the
others right after the system turn, so a turn can resume from a checkpoint there for as long
as it exists (docs/specs/agent-loop.md section 7.3).

The runner keeps a checkpoint at a prompt's end minus four tokens and does not merge it
away when the next request extends past it. So when the client offers ``anchor_boundary``
(Ollama's does), the anchor is one raw request whose end minus four tokens is the end of
the system turn: one full read when cold, no second request, and a turn right after it
resumes from the checkpoint. The engine's memory trim can still remove the checkpoint, so
under memory pressure a turn can land cold.

A client without it, or a backend that refuses it, gets the older two requests: the shared
system message followed by a one-token user message, twice, with a different token each
time, so the second departs from the first at the boundary. That checkpoint is not
protected: the next request that departs there destroys it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from contextlib import aclosing

from orchestrator.agent import PromptAssembler, prefix_digest
from orchestrator.model.types import (
    AnchorBoundaryUnsupportedError,
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    ToolSpec,
    TurnContext,
)

logger = logging.getLogger(__name__)

# Two different one-token user messages: the second departs from the first exactly at
# the system/user boundary.
ANCHOR_TOKENS: tuple[str, ...] = ("a", "b")

# Set once the one-request anchor has been reported unsupported, so the warning is logged
# once per process rather than once per anchor.
_warned_unsupported = False


def warm_key(system: ModelMessage, tools: list[ToolSpec]) -> str:
    """Name the background warm of one prompt prefix by its hash.

    The key is ``warm:`` and the SHA-256 of the system message, so every chat whose
    next turn starts with the same system message shares one warm. The callable
    tools' names go into the hash too, in order: the model's template renders their
    schemas into the same cached prefix, so two chats with one system message but
    different tools need two warms.

    Arguments:
        system: The system message the warm sends.
        tools: The callable tools sent with it.

    Returns:
        The background work key, ``warm:<hex digest>``.
    """
    digest = hashlib.sha256((system.content or "").encode())
    if tools:
        digest.update(b"\0" + json.dumps([tool.name for tool in tools]).encode())
    return f"warm:{digest.hexdigest()}"


class AnchorFailedError(RuntimeError):
    """The model backend answered an anchor request with an error."""


async def anchor_prompt_cache(
    client: ModelClient, model: str, ctx: TurnContext, *, assembler: PromptAssembler
) -> None:
    """Send the anchor for one turn context's system message.

    One raw request through the client's ``anchor_boundary`` when it has one, else (or
    when the backend refuses it) two templated requests. Each asks for a single token
    (``num_predict: 1``), so it costs the prompt read and nothing more.

    Arguments:
        client: The model client to send the requests through.
        model: The backend tag to anchor.
        ctx: A turn context carrying the project, tools, and ``now`` a real turn
            would have; its history is not read.
        assembler: The assembler real turns are built with, so the anchor's system
            message is theirs byte for byte.

    Raises:
        AnchorFailedError: If the backend answers a two-request anchor with an error.
        ModelBackendError: From the one-request path: a transient failure (any non-2xx
            other than 400), an ``error`` chunk, or a stream with no ``done`` chunk. It
            does not fall back, and it does not spend the unsupported warning.
        httpx.HTTPError: From the one-request path, on a transport failure.
    """
    global _warned_unsupported
    system, tools = assembler.build_system(ctx, model=model)
    logger.debug("anchor prefix %s", prefix_digest(system, tools))
    requests = [
        ModelRequest(
            model=model,
            messages=[system, ModelMessage(role="user", content=token)],
            tools=tools,
            max_tokens=1,
            # The first read is cold by design; it is not a cache miss to warn about.
            expect_cold=True,
        )
        for token in ANCHOR_TOKENS
    ]
    anchor_boundary = getattr(client, "anchor_boundary", None)
    if anchor_boundary is not None:
        try:
            await anchor_boundary(requests[0])
        except AnchorBoundaryUnsupportedError as exc:
            if not _warned_unsupported:
                _warned_unsupported = True
                logger.warning(
                    "the one-request prompt-cache anchor is unsupported (%s); "
                    "sending two requests instead",
                    exc.reason,
                )
            else:
                logger.debug(
                    "one-request anchor unsupported (%s); sending two requests", exc.reason
                )
        else:
            return
    for request in requests:
        async with aclosing(client.stream(request)) as stream:
            async for event in stream:
                if isinstance(event, Completed) and event.finish_reason == "error":
                    raise AnchorFailedError(f"the model backend failed the anchor on {model}")
