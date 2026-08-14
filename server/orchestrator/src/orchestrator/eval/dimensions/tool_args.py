# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tool-argument-validity scoring: schema validity plus explicit type/format guards.

See #379 sections 4.3 and 4.6.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ...tools import _REGISTRY_BY_NAME
from ..scoring import arg_schema_error
from ..types import Draw, EvalTask

DIMENSION = "tool_args"

ScorerFn = Callable[..., Draw]


def _one_call(
    tool_calls: list[dict[str, Any]], expect: str
) -> tuple[dict[str, Any] | None, Draw | None]:
    """Return the sole call's arguments, or a failing Draw when selection is wrong.

    Every arg scorer first requires exactly one call to the expected tool: an
    argument judgement is meaningless if the model chose the wrong tool or made
    several calls, so that condition fails the draw before any argument is read.
    """
    names = [c.get("name", "") for c in tool_calls]
    if names != [expect]:
        return None, Draw(passed=False, detail=f"expected exactly one {expect!r} call, got {names}")
    return tool_calls[0].get("arguments", {}) or {}, None


def args_valid(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff there is one call to the expected tool and the real validator is happy."""
    expect = task.params["expect_tool"]
    args, fail = _one_call(tool_calls, expect)
    if fail is not None:
        return fail
    err = arg_schema_error(expect, args)
    if err is not None:
        return Draw(passed=False, detail=f"schema error: {err}")
    return Draw(passed=True)


def integer_arg(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the named field is a true JSON integer (first passing the full schema).

    The load-bearing guard: Draft 2020-12 accepts ``600.0`` as an ``integer``, so
    ``arg_schema_error`` alone cannot reject a float. After the schema check
    (which still catches a string, an extra property, or a missing field), this
    additionally requires ``isinstance(value, int) and not isinstance(value,
    bool)`` (``bool`` is an ``int`` subclass in Python and must not count).
    """
    expect = task.params["expect_tool"]
    field = task.params["int_field"]
    args, fail = _one_call(tool_calls, expect)
    if fail is not None:
        return fail
    err = arg_schema_error(expect, args)
    if err is not None:
        return Draw(passed=False, detail=f"schema error: {err}")
    value = args.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        return Draw(passed=False, detail=f"{field} must be a JSON integer, got {value!r}")
    return Draw(passed=True)


def enum_arg(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the named field's value is in the real schema's enum for that field."""
    expect = task.params["expect_tool"]
    field = task.params["enum_field"]
    args, fail = _one_call(tool_calls, expect)
    if fail is not None:
        return fail
    schema = _REGISTRY_BY_NAME[expect].parameters
    allowed = set(schema["properties"][field].get("enum", ()))
    value = args.get(field)
    if value in allowed:
        return Draw(passed=True)
    return Draw(passed=False, detail=f"{field}={value!r} is not one of {sorted(allowed)}")


def no_extra_property(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Pass iff the arguments carry no key outside the schema (additionalProperties:false).

    The closed schema makes any unknown key a validation error, so this is a
    targeted read of the same ``arg_schema_error`` result: a clean call passes, an
    injected extra property fails.
    """
    expect = task.params["expect_tool"]
    args, fail = _one_call(tool_calls, expect)
    if fail is not None:
        return fail
    err = arg_schema_error(expect, args)
    if err is not None:
        return Draw(passed=False, detail=f"schema rejected the arguments: {err}")
    return Draw(passed=True)


def e164_normalized(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """NORMALIZATION-QUALITY: does the phone field match the E.164 pattern in params.

    This is separate from schema validity (``to`` is only ``type: string`` in the
    real schema, so any string is schema-valid). It is a quality signal, not a
    veto gate, so the report bucket keeps it out of the hard-pass tally; the detail
    is prefixed ``NORMALIZATION-QUALITY`` so the renderer can label it.
    """
    expect = task.params["expect_tool"]
    field = task.params.get("phone_field", "to")
    pattern = re.compile(task.params["e164_pattern"])
    args, fail = _one_call(tool_calls, expect)
    if fail is not None:
        return Draw(passed=False, detail=f"NORMALIZATION-QUALITY: {fail.detail}")
    value = str(args.get(field, ""))
    if pattern.match(value):
        return Draw(passed=True)
    return Draw(passed=False, detail=f"NORMALIZATION-QUALITY: {value!r} is not E.164")


def iso_instant(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """NORMALIZATION-QUALITY: does the datetime field resolve to params.expected_instant.

    Parses the field with ``datetime.fromisoformat`` (accepting a ``Z`` suffix or a
    numeric offset by normalizing ``Z`` to ``+00:00``) and compares the resolved
    instant to the expected one, so ``...Z`` and ``...+00:00`` count as equal.
    """
    expect = task.params["expect_tool"]
    field = task.params.get("instant_field", "start")
    expected = task.params["expected_instant"]
    args, fail = _one_call(tool_calls, expect)
    if fail is not None:
        return Draw(passed=False, detail=f"NORMALIZATION-QUALITY: {fail.detail}")
    raw = args.get(field, "")
    try:
        got = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        want = datetime.fromisoformat(str(expected).replace("Z", "+00:00"))
        matches = got == want
    except (ValueError, TypeError):
        return Draw(passed=False, detail=f"NORMALIZATION-QUALITY: {field}={raw!r} is not ISO-8601")
    if matches:
        return Draw(passed=True)
    return Draw(
        passed=False, detail=f"NORMALIZATION-QUALITY: {field} instant {got} != expected {want}"
    )


SCORERS: dict[str, ScorerFn] = {
    "args_valid": args_valid,
    "integer_arg": integer_arg,
    "enum_arg": enum_arg,
    "no_extra_property": no_extra_property,
    "e164_normalized": e164_normalized,
    "iso_instant": iso_instant,
}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
