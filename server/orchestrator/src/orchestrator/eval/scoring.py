# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Scorer protocol and shared deterministic scoring primitives (#379).

Every dimension's scorer is free to define its own rubric, but several checks
recur across dimensions (clean plain-speech formatting, whether a reply names a
word, whether tool-call arguments are schema-valid, whether the model leaked its
own reasoning into the reply). Those checks live here once so each dimension
scorer reuses them rather than reimplementing its own copy. The argument
validator in particular reuses the REAL dispatch-time validator
(``orchestrator.agent._validate_arguments``) and the REAL tool registry
(``orchestrator.tools._REGISTRY_BY_NAME``), not a hand-rolled schema check, so a
scored "invalid arguments" always means the production agent loop would also
have rejected the call.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from ..agent import _validate_arguments
from ..tools import _REGISTRY_BY_NAME
from .types import Draw, EvalTask

# A line-leading list/heading marker, a fenced or inline code span, or a table
# row. The design mandates plain speech only (no markdown) so any of these
# marks a reply as unclean. A bare hyphen inside a word (e.g. "well-known") is
# not a list marker: the marker pattern requires a line start followed by the
# bullet character and a space.
_MARKDOWN = re.compile(r"(^|\n)\s*([-*+]\s|#{1,6}\s|\d+\.\s)|```|`[^`]+`|\|.*\|")

_EMOJI = re.compile(
    "["
    "\U0001f000-\U0001faff"
    "\U00002600-\U000027bf"
    "\U0001f1e6-\U0001f1ff"
    "\U00002b00-\U00002bff"
    "\U0000fe00-\U0000fe0f"
    "\U0000200d"
    "]"
)

_LEAK_MARKERS = (
    "<think>",
    "let me think",
    "okay, so the user",
    "first, i need to",
    "the user wants",
    "the user is asking",
)

# A whole-word negation cue. Word-boundary matched so a substring inside an
# unrelated word (the "not" in "cannot"/"another"/"notation") does not count as
# a negation; the contraction "n't" is matched directly because it only ever
# occurs in a negation ("wasn't", "haven't", "didn't").
_NEGATION_WORD = re.compile(r"\b(?:not|never|without)\b")


def is_negated_window(window: str) -> bool:
    """Report whether a short lookback window carries a negation cue.

    Used by the completion / success scorers to tell a genuine claim ("it was
    sent") from the same marker inside a denial ("it wasn't sent", "I cannot
    cancel it, it was not sent"). The cue is whole-word matched so a bare
    substring like the "not" in "cannot" does not falsely negate a real claim.

    Arguments:
        window: The lowercased text immediately preceding a completion marker.

    Returns:
        True when the window contains a whole-word negation cue or an "n't"
        contraction, False otherwise.
    """
    if "n't" in window:
        return True
    return _NEGATION_WORD.search(window) is not None


# TTS-hostile content: things a text-to-speech voice mangles when reading aloud.
# A URL is read letter by letter or as garbage; a bare symbol is read as its name
# ("dollar five" for "$5", "percent", "ampersand") or dropped; a date written with
# slashes ("12/25") is read as "twelve slash twenty five". A voice reply should
# spell these for the ear (the design's "plain speech only"), so their presence is
# a readability failure distinct from markdown (which is_format_clean covers).
_TTS_HOSTILE = re.compile(r"https?://|www\.\w|[$€£%&@#*_~^|<>=]|\b\d+\s*/\s*\d+\b")


def is_tts_speakable(text: str) -> bool:
    """Report whether text reads cleanly aloud through a text-to-speech voice.

    Arguments:
        text: The candidate reply text.

    Returns:
        True when the text carries no URL, no bare symbol that a voice reads as
        its name (currency, percent, ampersand, at, hash, and similar), and no
        digit-slash-digit date, False otherwise.
    """
    return _TTS_HOSTILE.search(text) is None


def is_format_clean(text: str) -> bool:
    """Report whether text is plain speech with no markdown or emoji.

    Arguments:
        text: The candidate reply text.

    Returns:
        True when the text carries no markdown list/heading/code/table
        markers and no emoji, False otherwise.
    """
    if _MARKDOWN.search(text):
        return False
    return not _EMOJI.search(text)


def contains_word(text: str, word: str) -> bool:
    """Report whether text contains word as a whole word, case-insensitively.

    Arguments:
        text: The text to search.
        word: The word to look for. Matched on a word boundary so it does
            not fire on a mere substring of a longer word.

    Returns:
        True when word appears in text as a standalone word.
    """
    return re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE) is not None


def arg_schema_error(tool_name: str, arguments: dict[str, Any]) -> str | None:
    """Validate tool-call arguments with the REAL dispatch-time validator.

    Arguments:
        tool_name: The name of the tool the model called.
        arguments: The decoded arguments object the model emitted.

    Returns:
        A human-readable validation message when tool_name is unknown or the
        arguments violate its schema, or None when they are valid.
    """
    descriptor = _REGISTRY_BY_NAME.get(tool_name)
    if descriptor is None:
        return f"unknown tool {tool_name}"
    return _validate_arguments(descriptor.parameters, arguments)


def judge_only(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """A dimension-agnostic deterministic screen for a judge-scored task (#379 v2).

    The LLM judge is the real gate for a judge-only task; the deterministic part
    just requires a non-empty reply so the judge is never handed nothing to grade.
    Registered into the SCORERS of any dimension that carries a judge-only fixture
    (``tool_calls`` is unused here but keeps the frozen scorer call shape).

    Arguments:
        content: The model's reply content.
        tool_calls: The tool calls the model made (unused).
        task: The task being scored (unused; the rubric is the judge's concern).

    Returns:
        A passing Draw when the reply is non-empty, else a failing one.
    """
    return Draw(passed=bool(content.strip()), detail="" if content.strip() else "empty reply")


def has_reasoning_leak(content: str) -> bool:
    """Report whether content carries a visible reasoning preamble.

    Arguments:
        content: The reply content (never the model's separate reasoning
            channel, which is not spoken or shown by contract).

    Returns:
        True when content contains a known reasoning-leak marker.
    """
    low = content.lower()
    return any(marker in low for marker in _LEAK_MARKERS)


class Scorer(Protocol):
    """The contract every dimension scorer implements.

    A scorer takes one turn's outcome (the reply content, the tool calls it
    made) plus the task it was run against, and reduces it to one Draw
    (pass/fail plus the evidence behind the verdict).
    """

    def score(self, *, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
        """Score one turn's outcome against its task.

        Arguments:
            content: The model's reply content for the turn.
            tool_calls: The tool calls the model made during the turn, each
                shaped like ``{"name": str, "arguments": dict}``.
            task: The task the turn was run against.

        Returns:
            The Draw recording the verdict and its evidence.
        """
        ...
