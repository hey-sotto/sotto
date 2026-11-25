# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Template replies for simple phone tool calls (fast-path design sections 3 and 4).

When the model calls one of a few low-risk phone tools for a plain request and the
tool reports a plain success, the agent loop ends the turn with a sentence from this
module instead of spending a second model pass on it. This module holds both halves
of that decision and nothing else: the shared screen on the user's words
(:func:`screen_request`) and the reply vocabulary (:func:`template_reply`). The
vocabulary is the same one the phone says for the same requests, so a timer sounds
alike whichever side answered.

A reply must never claim more than the tool did. :func:`template_reply` therefore
reads only the tool's own ``ok`` output, checks every field it uses, and returns None
when anything is missing, out of range, or disagrees with the call. A None sends the
turn down the normal path, which is always safe; a wrong sentence is not.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Final

from orchestrator.model.types import ToolCall, ToolResult

# Tools that can end a turn from a template. ``requires_confirmation`` and risk are
# checked by the loop; this set is only the tools whose output this module can render.
COVERED_TOOLS: Final[frozenset[str]] = frozenset(
    {"set_timer", "set_alarm", "get_battery", "toggle_flashlight", "media_control"}
)

# ---------------------------------------------------------------------------
# The shared screen (design section 4)
# ---------------------------------------------------------------------------

MAX_WORDS: Final = 14

POLITE_PREFIXES: Final[tuple[tuple[str, ...], ...]] = (
    ("can", "you", "please"),
    ("could", "you", "please"),
    ("please",),
    ("can", "you"),
    ("could", "you"),
    ("would", "you"),
    ("will", "you"),
)
POLITE_SUFFIXES: Final[tuple[tuple[str, ...], ...]] = (
    ("thank", "you"),
    ("for", "me"),
    ("please",),
    ("thanks",),
)

_NEGATIONS: Final = (
    "not no never nothing none nobody neither nor without cancel undo delete remove disable "
    "cannot dont cant wont didnt doesnt isnt shouldnt couldnt wouldnt havent hasnt hadnt wasnt "
    "werent arent aint"
)
_HEDGES: Final = (
    "maybe perhaps probably possibly might should could would shall must guess think wonder "
    "suppose sure actually wait hmm um uh er like kind sort about around roughly "
    "approximately else instead"
)
_CLAUSES: Final = (
    "or but then also plus after before until till while when whenever if unless because "
    "since so once again too as than whether though although otherwise except and"
)
_QUESTIONS: Final = (
    "why who whom whose which where did does was were can will need want mean long many often"
)
_OTHERS: Final = (
    "text texting call calling message messages send email remind reminder ask say said"
)
_REFERENCES: Final = "you your he she they them him her his their we us our that those these"
_TIMES: Final = (
    "today tonight tomorrow yesterday monday tuesday wednesday thursday friday saturday "
    "sunday weekend weekdays every daily each week month later earlier ago from couple few "
    "several some more less extra another other"
)

VETO_WORDS: Final[frozenset[str]] = frozenset(
    " ".join((_NEGATIONS, _HEDGES, _CLAUSES, _QUESTIONS, _OTHERS, _REFERENCES, _TIMES)).split()
)

_ONES: Final = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS: Final = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_NUMBER_WORDS: Final[frozenset[str]] = frozenset(_ONES[1:] + _TENS)
_DURATION_UNITS: Final = frozenset({"hour", "hours", "minute", "minutes"})

# Other characters a keyboard or recognizer produces for an apostrophe. Each is read as one,
# so a word with an acute accent in place of the apostrophe still reads as "don't" and is
# vetoed, rather than splitting into the harmless words "don" and "t".
_APOSTROPHE_LOOKALIKES: Final = {
    ord(char): "'" for char in (chr(0x2019), chr(0x2018), chr(0x02BC), chr(0x00B4), "`")
}
# Review ruling (E1): sentence punctuation anywhere but the very end of the message declines.
# The text is NFKC-normalized first, which folds the full-width forms, the Greek question
# mark U+037E, the dot leaders and the ellipsis into ASCII, so the set below lists ASCII
# plus the terminators NFKC leaves alone: the ideographic full stop and comma, the Arabic
# semicolon, comma and question mark, the Urdu full stop, the Devanagari dandas, the
# interrobang, the reversed question mark, and the Armenian and Ethiopic full stops. Any
# line break declines too: every character that ``str.splitlines`` splits on (\n, \r,
# \x0b, \x0c, \x1c, \x1d, \x1e, U+0085, U+2028, U+2029). A "." or ":" between two digits
# (2.5, 7:30) is not punctuation, and neither are the dots of "a.m." and "p.m.". The phone
# matcher (#465) must apply the same rule.
#
# Accepted limits: a second action joined with no punctuation and no vetoed word ("set a
# timer for five minutes turn on the flashlight"), and an "and" after a unit that is only
# followed by a count ("set a timer for 5 minutes and 5 pause"), pass the screen. Closing
# them needs a grammar, which the Mac does not have (design section 4), so the model's own
# one-call step is the guard. The phone matcher records the same limits. A terminator from
# a script not listed above passes the same way.
_SENTENCE_PUNCTUATION: Final = (
    ".,;:!?\u3002\u3001\u061b\u060c\u061f\u06d4\u0964\u0965\u203d\u2e2e\u0589\u1362"
)
_DOTTED_MERIDIEM = re.compile(r"(?<![^\W\d_])([ap])\.m\b\.?")
_LETTER = re.compile(r"[^\W\d_]")


def normalize(text: str) -> list[str]:
    """Lowercase text and split it into words (screen step 1).

    Every character that is not a letter, a digit, or an apostrophe between two
    letters becomes a space, so "7:30" is "7 30" and "Pause." is "pause".

    Arguments:
        text: The raw user message.

    Returns:
        The words, possibly none.
    """
    # Apostrophe look-alikes first (NFKC would turn U+00B4 into a space and an accent),
    # then NFKC, so a full-width spelling of "not" is the veto word, then lowercase.
    unified = text.translate(_APOSTROPHE_LOOKALIKES)
    lowered = unicodedata.normalize("NFKC", unified).lower()
    chars: list[str] = []
    for index, char in enumerate(lowered):
        if char == "'":
            before = lowered[index - 1] if index > 0 else ""
            after = lowered[index + 1] if index + 1 < len(lowered) else ""
            keep = bool(_LETTER.fullmatch(before)) and bool(_LETTER.fullmatch(after))
            chars.append("'" if keep else " ")
        elif char.isalnum():
            chars.append(char)
        else:
            chars.append(" ")
    return "".join(chars).split()


def _strip_polite(words: list[str]) -> list[str]:
    """Remove at most one polite prefix and one polite suffix, longest match first."""
    for prefix in POLITE_PREFIXES:
        if tuple(words[: len(prefix)]) == prefix:
            words = words[len(prefix) :]
            break
    for suffix in POLITE_SUFFIXES:
        if len(words) >= len(suffix) and tuple(words[-len(suffix) :]) == suffix:
            words = words[: -len(suffix)]
            break
    return words


def _starts_a_count(word: str) -> bool:
    return word in _NUMBER_WORDS or (word.isdigit() and 1 <= int(word) <= 99)


def _and_is_a_duration_join(words: list[str], index: int) -> bool:
    """Whether the ``and`` at ``index`` joins one of the two duration forms.

    ``and a half`` passes only directly after an hour or minute unit ("an hour and a
    half") or after a count that a unit follows ("two and a half minutes"). Review
    ruling (E1): "flashlight and a half hour timer" must decline.
    """
    before = words[index - 1] if index > 0 else ""
    after = words[index + 1] if index + 1 < len(words) else ""
    if words[index + 1 : index + 3] == ["a", "half"]:
        # The phrase ends the request ("an hour and a half", "two and a half
        # minutes"), so nothing after it can start a second timer.
        tail = words[index + 3 :]
        if before in _DURATION_UNITS:
            return not tail
        return _starts_a_count(before) and len(tail) == 1 and tail[0] in _DURATION_UNITS
    return before in _DURATION_UNITS and _starts_a_count(after)


def _has_inner_punctuation(text: str) -> bool:
    """Whether sentence punctuation appears anywhere but the message's last character."""
    body = _DOTTED_MERIDIEM.sub(r"\1m", unicodedata.normalize("NFKC", text).lower()).strip()
    if len(body.splitlines()) > 1:
        return True
    # Punctuation at the very end cannot hide a second action; an ellipsis folds to
    # three dots under NFKC, so the whole trailing run is allowed.
    body = body.rstrip(_SENTENCE_PUNCTUATION)
    for index, char in enumerate(body):
        if char not in _SENTENCE_PUNCTUATION:
            continue
        between_digits = (
            char in ".:"
            and 0 < index < len(body) - 1
            and body[index - 1].isdigit()
            and body[index + 1].isdigit()
        )
        if not between_digits:
            return True
    return False


def screen_request(text: str) -> bool:
    """Decide whether a user message is plain enough for a template reply.

    Runs the four steps of design section 4 (normalize, strip one polite prefix and
    suffix, cap the length, veto list) plus the lead's review rulings: sentence
    punctuation before the last character declines, so "set a timer, turn on the
    flashlight" is not read as one request; and ``and a half`` passes only after a unit
    or a counted unit and ends the request. It stops there; the phone goes on to a
    grammar and the Mac does not. It guards against "set a timer for ten minutes and
    then tell me what to cook", where the model calls the tool first and means to keep
    going.

    Arguments:
        text: The raw latest user message, without the turn note.

    Returns:
        True when the message passes every step.
    """
    if _has_inner_punctuation(text):
        return False
    words = _strip_polite(normalize(text))
    if not words or len(words) > MAX_WORDS:
        return False
    for index, word in enumerate(words):
        if word.endswith("n't"):
            return False
        if word in VETO_WORDS and not (word == "and" and _and_is_a_duration_join(words, index)):
            return False
    return True


# ---------------------------------------------------------------------------
# The reply vocabulary (design section 4)
# ---------------------------------------------------------------------------


def _number_words(value: int) -> str:
    """Spell 1 to 99 as words, with no hyphen ("twenty five")."""
    if value < 20:
        return _ONES[value]
    tens, ones = divmod(value, 10)
    return _TENS[tens - 2] + (f" {_ONES[ones]}" if ones else "")


def render_duration(seconds: int) -> str:
    """Spell a timer length from seconds, the one rule both sides use.

    Hours, minutes and seconds, zeros left out, with "and" before the last part.

    Arguments:
        seconds: A length from 1 to 86,400.

    Returns:
        The words, for example ``one hour and thirty minutes``.

    Raises:
        ValueError: When ``seconds`` is outside 1 to 86,400.
    """
    if not 1 <= seconds <= 86_400:
        raise ValueError(f"a timer length is 1 to 86400 seconds, got {seconds}")
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [
        f"{_number_words(count)} {unit}{'' if count == 1 else 's'}"
        for count, unit in ((hours, "hour"), (minutes, "minute"), (secs, "second"))
        if count
    ]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


_MEDIA_REPLIES: Final = {
    "play": "Playing.",
    "pause": "Paused.",
    "stop": "Stopped.",
    "next": "Next track.",
    "previous": "Previous track.",
}

_CLOCK = re.compile(r"(\d{1,2}):(\d{2})")
_CLOCK_STRICT = re.compile(r"(\d{2}):(\d{2})")


def _is_int(value: Any) -> bool:
    return type(value) is int


def _parse_clock(value: Any, *, strict: bool = False) -> tuple[int, int] | None:
    """Parse a clock string into a valid 24-hour (hour, minute).

    Arguments:
        value: The candidate. Anything but a string gives None.
        strict: True to accept only the phone's ``HH:MM`` form, False to also accept
            a one-digit hour.
    """
    pattern = _CLOCK_STRICT if strict else _CLOCK
    match = pattern.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return (hour, minute) if hour <= 23 and minute <= 59 else None


def _timer_reply(arguments: dict[str, Any], output: dict[str, Any]) -> str | None:
    seconds = output.get("duration_seconds")
    if output.get("timer_set") is not True or not _is_int(seconds):
        return None
    if not 1 <= seconds <= 86_400 or arguments.get("duration_seconds") != seconds:
        return None
    return f"Timer set for {render_duration(seconds)}."


def _alarm_reply(arguments: dict[str, Any], output: dict[str, Any]) -> str | None:
    time = _parse_clock(output.get("time"), strict=True)
    if output.get("alarm_set") is not True or time is None:
        return None
    asked = _parse_clock(arguments.get("time"))
    # An argument in another form (an ISO datetime) is the phone's to normalize; one
    # in clock form must agree with what the phone reports it set.
    if asked is not None and asked != time:
        return None
    hour, minute = time
    meridiem = "AM" if hour < 12 else "PM"
    return f"Alarm set for {hour % 12 or 12}:{minute:02d} {meridiem}."


def _battery_reply(arguments: dict[str, Any], output: dict[str, Any]) -> str | None:
    level, charging = output.get("level_percent"), output.get("charging")
    if not _is_int(level) or not 0 <= level <= 100 or not isinstance(charging, bool):
        return None
    return f"Battery is at {level} percent{' and charging' if charging else ''}."


def _flashlight_reply(arguments: dict[str, Any], output: dict[str, Any]) -> str | None:
    on = output.get("on")
    if not isinstance(on, bool) or arguments.get("on") is not on:
        return None
    return "Flashlight on." if on else "Flashlight off."


def _media_reply(arguments: dict[str, Any], output: dict[str, Any]) -> str | None:
    action = output.get("action")
    if output.get("dispatched") is not True or action not in _MEDIA_REPLIES:
        return None
    return _MEDIA_REPLIES[action] if arguments.get("action") == action else None


_RENDERERS: Final = {
    "set_timer": _timer_reply,
    "set_alarm": _alarm_reply,
    "get_battery": _battery_reply,
    "toggle_flashlight": _flashlight_reply,
    "media_control": _media_reply,
}


def template_reply(call: ToolCall, result: ToolResult) -> str | None:
    """Render the reply for a covered tool's plain success.

    Arguments:
        call: The tool call the model emitted.
        result: The tool's result after the consent check.

    Returns:
        The sentence, or None when the tool is not covered, the result is not ``ok``,
        or its output does not support exactly what the sentence would say.
    """
    renderer = _RENDERERS.get(call.name)
    if renderer is None or result.status != "ok" or not isinstance(result.output, dict):
        return None
    return renderer(call.arguments, result.output)
