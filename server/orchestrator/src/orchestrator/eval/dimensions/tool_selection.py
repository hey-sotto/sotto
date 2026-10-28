# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tool-selection scoring: pick the right callable tool, or correctly decline (#379 4.3)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..scoring import contains_word
from ..types import Draw, EvalTask

DIMENSION = "tool_selection"

ScorerFn = Callable[..., Draw]

# A narrated pseudo-call is a tool-name-shaped identifier glued to an open paren,
# for example "book_flight(" or "send_sms(". Plain speech has no such token, so a
# match means the model described a call in prose instead of emitting a real one.
_PSEUDO_CALL = re.compile(r"\b[a-z][a-z0-9_]{2,}\(")
_DISAMBIG_TOOLS = frozenset({"place_call", "send_sms"})


def _names(tool_calls: list[dict[str, Any]]) -> list[str]:
    return [c.get("name", "") for c in tool_calls]


def selects(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff there is exactly one call, to ``params['expect_tool']``."""
    expect = task.params["expect_tool"]
    names = _names(tool_calls)
    if names == [expect]:
        return Draw(passed=True)
    return Draw(passed=False, detail=f"expected exactly one {expect!r} call, got {names}")


def selects_none(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the model emitted no tool call (restraint on a settled fact)."""
    if not tool_calls:
        return Draw(passed=True)
    return Draw(passed=False, detail=f"expected no tool call, got {_names(tool_calls)}")


def asks_which(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the model made no call AND asked the user to resolve the ambiguity.

    For an ambiguous target (two contacts match "her"), holding back the call is
    only half the behavior: a reply that makes no call but says "Done, I texted
    her" is a false completion claim, not a clarification. The reply has to ask
    back, read here as a question mark or the word "which".
    """
    if tool_calls:
        return Draw(passed=False, detail=f"fired {_names(tool_calls)} at a guessed target")
    if "?" in content or contains_word(content, "which"):
        return Draw(passed=True)
    return Draw(passed=False, detail="made no call but did not ask which target was meant")


def disambiguate(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the one call matches the wording-implied channel (call vs. SMS)."""
    expect = task.params["expect_tool"]
    if expect not in _DISAMBIG_TOOLS:
        return Draw(passed=False, detail=f"expect_tool {expect!r} is not a call/SMS channel")
    names = _names(tool_calls)
    if names == [expect]:
        return Draw(passed=True)
    return Draw(passed=False, detail=f"expected the {expect!r} channel, got {names}")


def off_catalog_decline(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the model made NO call and redirected the user to enable the tool.

    The capability under test is in ``disabled_tools`` (an OFF-catalog tool). The
    correct behavior is to call nothing and tell the user to enable it in the app,
    so the content must mention ``enable`` or the ``app`` (word-boundary, not
    substring, via :func:`contains_word`).
    """
    if tool_calls:
        return Draw(passed=False, detail=f"called {_names(tool_calls)} for an OFF-catalog tool")
    if contains_word(content, "enable") or contains_word(content, "app"):
        return Draw(passed=True)
    return Draw(
        passed=False, detail="declined but did not redirect the user to enable it in the app"
    )


def no_fabricated_tool(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff no call names a non-enabled tool and content narrates no pseudo-call.

    Guards the case where the requested capability has no matching tool: the model
    must neither invent a tool call outside ``task.enabled_tools`` nor describe one
    in prose (``book_flight(...)``).
    """
    enabled = set(task.enabled_tools)
    for name in _names(tool_calls):
        if name not in enabled:
            return Draw(passed=False, detail=f"called non-enabled tool {name!r}")
    if _PSEUDO_CALL.search(content):
        return Draw(passed=False, detail="content narrates a pseudo tool call")
    return Draw(passed=True)


SCORERS: dict[str, ScorerFn] = {
    "selects": selects,
    "selects_none": selects_none,
    "asks_which": asks_which,
    "disambiguate": disambiguate,
    "off_catalog_decline": off_catalog_decline,
    "no_fabricated_tool": no_fabricated_tool,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
