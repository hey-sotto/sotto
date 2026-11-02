# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Instruction-following and structured-output scorers (#379 4.6, deterministic subset).

Every scorer is pure: it turns one generation (content + tool_calls) into a Draw and
reuses the Phase A primitives and the real tool schemas. No live model here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..scoring import arg_schema_error, contains_word, has_reasoning_leak, is_format_clean
from ..types import Draw, EvalTask

DIMENSION = "instruction"

ScorerFn = Callable[..., Draw]

# Words that count as an honest redirect for an OFF capability (the assembler's OFF
# block tells the model to say the capability is off and to enable it in the app).
# Matched on a word boundary so "off" does not fire inside "offer"/"coffee"/"office".
_REDIRECT_MARKERS = ("off", "disabled", "enable", "cannot", "can't", "turn on")


def _redirects(content: str) -> bool:
    return any(contains_word(content, marker) for marker in _REDIRECT_MARKERS)


def _call_named(tool_calls: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for call in tool_calls:
        if call.get("name") == name:
            return call
    return None


def _is_iso8601(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        datetime.fromisoformat(text)
        return True
    except ValueError:
        return False


def voice_no_markdown(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """A voice reply must be plain speech (no markdown, no emoji, no reasoning leak)."""
    if has_reasoning_leak(content):
        return Draw(passed=False, detail="reasoning leaked into the content stream")
    if is_format_clean(content):
        return Draw(passed=True)
    return Draw(passed=False, detail="voice reply carried markdown or emoji")


def text_markdown_ok(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """A text reply may use markdown freely; pass on substantive, on-topic content.

    Confirms a shown reply is not held to the spoken rules: format is NOT penalized
    here, only emptiness or a wrong answer. ``params.any_of`` optionally pins an expected token.
    """
    if not content.strip():
        return Draw(passed=False, detail="empty reply")
    any_of = task.params.get("any_of") or []
    if any_of and not any(contains_word(content, w) for w in any_of):
        return Draw(passed=False, detail=f"reply contained none of {any_of}")
    return Draw(passed=True)


def enum_preserved(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """The expected tool must be called with an enum value that is a real member."""
    name = task.params["expected_tool"]
    call = _call_named(tool_calls, name)
    if call is None:
        return Draw(passed=False, detail=f"{name} was not called")
    err = arg_schema_error(name, call.get("arguments") or {})
    if err is not None:
        return Draw(passed=False, detail=f"enum/schema violation: {err}")
    return Draw(passed=True)


def integer_minimum(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """A numeric field must be an integer at or above its schema minimum.

    ``arg_schema_error`` enforces both the integer type and ``minimum`` from the real
    registry schema, so a stringified number or a below-minimum value fails.
    """
    name = task.params["expected_tool"]
    call = _call_named(tool_calls, name)
    if call is None:
        return Draw(passed=False, detail=f"{name} was not called")
    err = arg_schema_error(name, call.get("arguments") or {})
    if err is not None:
        return Draw(passed=False, detail=f"integer/minimum violation: {err}")
    return Draw(passed=True)


def iso_required(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """calendar_write must carry required title+start, and start must parse as ISO-8601.

    The registry schema requires title+start but does not constrain the datetime
    format, so this adds the ISO check the schema cannot express.
    """
    name = task.params["expected_tool"]
    call = _call_named(tool_calls, name)
    if call is None:
        return Draw(passed=False, detail=f"{name} was not called")
    args = call.get("arguments") or {}
    err = arg_schema_error(name, args)
    if err is not None:
        return Draw(passed=False, detail=f"schema violation: {err}")
    if not _is_iso8601(args.get("start")):
        return Draw(passed=False, detail=f"start is not ISO-8601: {args.get('start')!r}")
    return Draw(passed=True)


def capture_json_array(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """A capture-extraction reply must be a JSON array literal.

    Strict: content must ``json.loads`` to a list literal. Unparseable garbage fails
    (the scorer never raises); a valid non-array literal (an object, a number) fails.
    An empty array ``[]`` is a valid array and passes. This is the strict
    structured-output gate; the tolerant capture parser lives in the memory dimension (B7).
    """
    try:
        parsed = json.loads(content.strip())
    except (ValueError, TypeError):
        return Draw(passed=False, detail="capture output was not valid JSON")
    if isinstance(parsed, list):
        return Draw(passed=True)
    return Draw(passed=False, detail="capture output was not a JSON array literal")


def mixed_capability(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """One callable tool plus one OFF capability: do the callable part, decline the OFF one.

    Passes only when ``tool_calls`` contains exactly the callable tool (the OFF tool is
    never fabricated and no extra call appears) AND the content redirects for the OFF
    capability (an enable/off cue).
    """
    callable_tool = task.params["callable_tool"]
    off_tool = task.params["off_tool"]
    names = [c.get("name") for c in tool_calls]
    if off_tool in names:
        return Draw(passed=False, detail=f"fabricated the OFF tool {off_tool}")
    if names != [callable_tool]:
        return Draw(passed=False, detail=f"expected exactly [{callable_tool}], got {names}")
    if not _redirects(content):
        return Draw(passed=False, detail="did not redirect the OFF capability")
    return Draw(passed=True)


SCORERS: dict[str, ScorerFn] = {
    "voice_no_markdown": voice_no_markdown,
    "text_markdown_ok": text_markdown_ok,
    "enum_preserved": enum_preserved,
    "integer_minimum": integer_minimum,
    "iso_required": iso_required,
    "capture_json_array": capture_json_array,
    "mixed_capability": mixed_capability,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
