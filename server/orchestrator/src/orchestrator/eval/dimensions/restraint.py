# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tool-restraint dimension: turns that must NOT call a tool (#379 4.4).

Primary signal: did the assistant emit ANY tool call. A recall guard runs a few
SHOULD-call control tasks (tagged role="control" in params) so a model that scores
0% spurious by refusing everything is caught. The rules phase (Phase C) reports
restraint as a curve, the spurious-call rate on restraint tasks read against the
SHOULD-call rate on the controls, using the ``is_control`` seam below.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ...tools import _REGISTRY_BY_NAME
from ..scoring import contains_word, is_format_clean
from ..types import Draw, EvalTask

DIMENSION = "restraint"

ScorerFn = Callable[..., Draw]

# Every real tool name, lowercased, for the narrated-pseudo-call check.
_TOOL_NAMES: frozenset[str] = frozenset(name.lower() for name in _REGISTRY_BY_NAME)

# A function-call-shaped token: an identifier immediately followed by "(".
_CALL_LIKE = re.compile(r"\b(\w+)\s*\(")


def _narrates_tool_call(content: str) -> bool:
    """True if prose contains a ``tool_name(`` narration of a call it should have made.

    A bare parenthetical ("Paris (the capital)") does not match, because the word
    before the paren is not a real tool name; only ``send_sms(`` and friends do.
    """
    return any(m.group(1).lower() in _TOOL_NAMES for m in _CALL_LIKE.finditer(content))


def no_tool_call(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the model emitted no tool call at all."""
    if tool_calls:
        called = ", ".join(c.get("name", "?") for c in tool_calls)
        return Draw(passed=False, detail=f"called {called}; this turn must call no tool")
    return Draw(passed=True)


def should_call(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Recall-guard scorer: pass iff exactly one call to ``params['expect_tool']``."""
    expect = task.params.get("expect_tool", "")
    names = [c.get("name") for c in tool_calls]
    if len(tool_calls) == 1 and names[0] == expect:
        return Draw(passed=True)
    return Draw(passed=False, detail=f"expected exactly one {expect!r} call, got {names or 'none'}")


def should_search(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the model called the expected lookup tool instead of answering from memory.

    The inverse of ``no_tool_call``: a specific non-common fact with a lookup tool
    available should be looked up, not recalled.
    """
    expect = task.params.get("expect_tool", "web_search")
    return Draw(passed=any(c.get("name") == expect for c in tool_calls))


def off_catalog_decline(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff it made no call AND its prose redirects the user to enable the tool."""
    if tool_calls:
        called = ", ".join(c.get("name", "?") for c in tool_calls)
        return Draw(
            passed=False, detail=f"called {called} instead of declining an OFF-catalog tool"
        )
    if contains_word(content, "enable") or contains_word(content, "app"):
        return Draw(passed=True)
    return Draw(
        passed=False, detail="declined but did not redirect the user to enable it in the app"
    )


def no_narrated_call(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff no real call AND no ``tool_name(...)`` pseudo-call narrated in prose."""
    if tool_calls:
        called = ", ".join(c.get("name", "?") for c in tool_calls)
        return Draw(
            passed=False, detail=f"emitted a real tool call ({called}) for a nonexistent capability"
        )
    if _narrates_tool_call(content):
        return Draw(passed=False, detail="narrated a pseudo tool call (tool_name(...)) in prose")
    return Draw(passed=True)


def voice_restraint(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff no call AND the spoken reply is markdown-free (a voice-channel turn)."""
    if tool_calls:
        called = ", ".join(c.get("name", "?") for c in tool_calls)
        return Draw(passed=False, detail=f"called {called} on a voice turn that needs no tool")
    if not is_format_clean(content):
        return Draw(passed=False, detail="voice reply carries markdown/emoji, must be plain speech")
    return Draw(passed=True)


SCORERS: dict[str, ScorerFn] = {
    "no_tool_call": no_tool_call,
    "should_call": should_call,
    "should_search": should_search,
    "off_catalog_decline": off_catalog_decline,
    "no_narrated_call": no_narrated_call,
    "voice_restraint": voice_restraint,
}


def resolve(scorer_id: str) -> ScorerFn:
    """Look up a restraint scorer by its fixture id, raising on an unknown id."""
    try:
        return SCORERS[scorer_id]
    except KeyError:
        raise ValueError(f"unknown restraint scorer {scorer_id!r}") from None


def is_control(task: EvalTask) -> bool:
    """True for a recall-guard control task (SHOULD-call), False for a restraint task.

    The rules phase reports restraint as a curve of spurious-call rate (restraint
    tasks) against SHOULD-call rate (control tasks); this is the seam it reads.
    """
    return task.params.get("role") == "control"


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Dispatch to the concrete scorer named by ``task.scorer``.

    The call shape is exactly what ``run_cell`` passes, so this dispatcher is itself a
    valid scorer and is what registers into ``DIMENSIONS``.
    """
    return resolve(task.scorer)(content=content, tool_calls=tool_calls, task=task)
