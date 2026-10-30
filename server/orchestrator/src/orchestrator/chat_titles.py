# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Titles for new chats, written from the first message (#396).

A completion turn that creates a chat titles it at once with :func:`fallback_title`,
the first few words of the user's message, so the chat never sits untitled in a
listing. Once the reply is done, :func:`generate_title` asks the same model for a
title of at most five words, and the caller swaps it in only when the chat still
carries the stand-in it set, so an owner's rename made meanwhile always wins.

Everything here is pure or behind the :class:`~orchestrator.model.types.ModelClient`
boundary, so the rules are unit-testable with no model. The caller owns the timeout
and the error handling: a title is a convenience and must never fail a turn.
"""

from __future__ import annotations

import re

from orchestrator.model.types import (
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    TextDelta,
)

# How many words of the first message stand in as the title until the model's lands.
FALLBACK_WORDS = 6

# The stand-in's character cap, well under the 200-character title limit
# (data-and-rest.md section 3), so one very long word cannot fill a listing row.
MAX_FALLBACK_CHARS = 60

# The longest model title accepted, in words and in characters. Anything longer is
# not a title (the model explained itself, or ignored the instruction), so the
# stand-in is kept rather than storing a sentence.
MAX_TITLE_WORDS = 5
MAX_TITLE_CHARS = 60

# A title is a few tokens. The cap bounds a model that ignores the instruction and
# starts explaining, so the post-reply step stays short.
TITLE_MAX_TOKENS = 24

# Low, so the title follows the conversation rather than inventing a theme.
TITLE_TEMPERATURE = 0.2

# How much of the first message and the reply the title call sees. A title needs
# the gist, not the whole turn, and every extra character is prompt the model has to
# read before it can answer.
_MESSAGE_CHARS = 1000
_REPLY_CHARS = 500

TITLE_INSTRUCTION = (
    "You name conversations. Reply with the title only: at most five words, "
    "in the language of the conversation, with no quotes, no markdown, no "
    "punctuation at the end, and no explanation."
)

_WHITESPACE = re.compile(r"\s+")
_LABEL = re.compile(r"^title\s*:\s*", re.IGNORECASE)
# Wrapping characters a model puts around a title: quotes, backticks, and markdown
# emphasis. A heading mark is stripped from the front only, so "C#" survives.
_WRAPPERS = "\"'`*_\u201c\u201d\u2018\u2019\u00ab\u00bb "
_TRAILING = ".!?,;:\u2026"


def _collapse(text: str) -> str:
    """Collapse every run of whitespace (newlines included) to one space and trim.

    Arguments:
        text: The text to normalize.

    Returns:
        The text on one line.
    """
    return _WHITESPACE.sub(" ", text).strip()


def fallback_title(message: str) -> str | None:
    """Return the stand-in title for a chat: the first words of its first message.

    Arguments:
        message: The user's first message.

    Returns:
        The first :data:`FALLBACK_WORDS` words on one line, capped at
        :data:`MAX_FALLBACK_CHARS`, or None when the message has no words.
    """
    words = _collapse(message).split(" ")
    title = " ".join(words[:FALLBACK_WORDS]).strip()
    if not title:
        return None
    if len(title) > MAX_FALLBACK_CHARS:
        title = title[:MAX_FALLBACK_CHARS].rstrip()
    return title


def clean_title(raw: str) -> str | None:
    """Reduce the model's answer to a bare title, or refuse it.

    Takes the first non-blank line, drops a ``Title:`` label, strips wrapping quotes
    and markdown and trailing punctuation, and collapses whitespace.

    Arguments:
        raw: The model's answer to the title request.

    Returns:
        The title, or None when nothing is left or it is longer than
        :data:`MAX_TITLE_WORDS` words or :data:`MAX_TITLE_CHARS` characters.
    """
    title = next((part for part in raw.splitlines() if part.strip()), "")
    previous = None
    while title != previous:
        previous = title
        title = _LABEL.sub("", title.lstrip("#").strip(_WRAPPERS)).rstrip(_TRAILING)
    title = _collapse(title)
    if not title:
        return None
    if len(title.split(" ")) > MAX_TITLE_WORDS or len(title) > MAX_TITLE_CHARS:
        return None
    return title


def build_title_request(model: str, first_message: str, reply: str) -> ModelRequest:
    """Build the one-shot request that asks the model for a chat title.

    Arguments:
        model: The backend tag the turn ran on.
        first_message: The user's first message in the chat.
        reply: The assistant's reply to it.

    Returns:
        A short, low-temperature, tool-free completion request.
    """
    prompt = "First message:\n" + first_message.strip()[:_MESSAGE_CHARS]
    if reply.strip():
        prompt += "\n\nReply:\n" + reply.strip()[:_REPLY_CHARS]
    prompt += "\n\nTitle:"
    return ModelRequest(
        model=model,
        messages=[
            ModelMessage(role="system", content=TITLE_INSTRUCTION),
            ModelMessage(role="user", content=prompt),
        ],
        temperature=TITLE_TEMPERATURE,
        max_tokens=TITLE_MAX_TOKENS,
    )


def is_title_request(request: ModelRequest) -> bool:
    """Whether a model request is a title call rather than a turn's reply.

    Arguments:
        request: A request sent to the model boundary.

    Returns:
        True when the request is one :func:`build_title_request` built.
    """
    return bool(request.messages) and request.messages[0].content == TITLE_INSTRUCTION


async def generate_title(
    client: ModelClient, *, model: str, first_message: str, reply: str
) -> str | None:
    """Ask the model for a short title for a new chat.

    Thinking is off on this call as on every Ollama call (agent-loop.md 4.1). The
    caller bounds it with a timeout and treats any exception as "keep the stand-in".

    Arguments:
        client: The model boundary.
        model: The backend tag the turn ran on.
        first_message: The user's first message in the chat.
        reply: The assistant's reply to it.

    Returns:
        The cleaned title, or None when the answer is not a usable title.
    """
    request = build_title_request(model, first_message, reply)
    parts: list[str] = []
    async for event in client.stream(request):
        if isinstance(event, TextDelta):
            parts.append(event.text)
        elif isinstance(event, Completed):
            if event.finish_reason == "error":
                return None
            break
    return clean_title("".join(parts))
