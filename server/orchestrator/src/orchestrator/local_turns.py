# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The request shape and time rules of ``POST /v1/local-turns`` (fast-path design 2).

The phone answers a simple command itself (a timer, the battery, the flashlight, a
media key) and reports the exchange afterwards. This module holds what the route
validates before it writes anything, and the clamp that places the record's messages
in time. The route, the chat resolution and the storage live in ``main`` and the
chat store; nothing here touches either.
"""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, Final, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from orchestrator.fast_replies import COVERED_TOOLS
from orchestrator.tools import TOOL_REGISTRY

MAX_TEXT_CHARS: Final = 2000
"""Longest ``user`` or ``assistant`` text a record may carry."""

MAX_ERROR_CODE_CHARS: Final = 64
"""Longest ``tool.error_code``."""

MAX_AGE_S: Final = 7 * 24 * 3600.0
"""How far before receipt a record's ``occurred_at`` may place its messages."""

_TURN_ID_PATTERN: Final = re.compile(r"[0-9A-Za-z-]{8,64}")

type TerminalStatus = Literal["ok", "denied", "error", "unavailable", "timeout"]

_DESCRIPTORS: Final = {d.name: d for d in TOOL_REGISTRY if d.name in COVERED_TOOLS}


class LocalTurnTool(BaseModel):
    """The tool call a phone-handled turn ran.

    Arguments:
        name: One of the five tools the phone handles itself.
        status: The phone's terminal status for the call.
        arguments: The call's arguments, valid against the tool's schema.
        error_code: The phone's error code on a non-ok status, or None.
    """

    model_config = ConfigDict(extra="ignore")

    name: str
    status: TerminalStatus
    arguments: dict[str, Any]
    error_code: Annotated[str, StringConstraints(max_length=MAX_ERROR_CODE_CHARS)] | None = None

    @model_validator(mode="after")
    def _known_tool_with_valid_arguments(self) -> LocalTurnTool:
        descriptor = _DESCRIPTORS.get(self.name)
        if descriptor is None:
            raise ValueError(f"tool {self.name!r} is not one the phone handles itself")
        error = best_match(Draft202012Validator(descriptor.parameters).iter_errors(self.arguments))
        if error is not None:
            raise ValueError(f"arguments for {self.name} are invalid: {error.message}")
        return self


class LocalTurnRequest(BaseModel):
    """Request body for ``POST /v1/local-turns`` (api.md 7.9).

    Arguments:
        turn_id: The phone's id for the spoken turn: 8 to 64 letters, digits or
            hyphens. With the verified peer it is the idempotency key.
        occurred_at: When the exchange happened, Unix seconds on the phone's clock.
        user: What the owner said.
        assistant: The reply the phone spoke.
        tool: The tool call it ran, or None for an exchange with no tool.
    """

    model_config = ConfigDict(extra="ignore")

    turn_id: str
    occurred_at: float = Field(strict=True)
    user: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    assistant: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    tool: LocalTurnTool | None = None

    @field_validator("turn_id")
    @classmethod
    def _well_formed_turn_id(cls, value: str) -> str:
        if _TURN_ID_PATTERN.fullmatch(value) is None:
            raise ValueError("turn_id must be 8 to 64 letters, digits, or hyphens")
        return value

    @field_validator("occurred_at")
    @classmethod
    def _finite_time(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("occurred_at must be a finite number")
        return value

    @field_validator("user", "assistant")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value


class LocalTurnResponse(BaseModel):
    """Answer to ``POST /v1/local-turns``: where the record lives.

    Arguments:
        turn_id: The record's turn id.
        chat_id: The chat it is stored in.
        project_id: That chat's project now.
    """

    turn_id: str
    chat_id: str
    project_id: str | None


def clamp_occurred_at(occurred_at: float, *, now: float) -> float:
    """Place a phone-reported time inside the window the Mac trusts.

    A phone clock can be wrong or a record can wait offline, so the time is held to
    no later than receipt and no earlier than :data:`MAX_AGE_S` before it.

    Arguments:
        occurred_at: The record's time.
        now: The receipt time.

    Returns:
        ``occurred_at`` limited to ``[now - MAX_AGE_S, now]``.
    """
    return min(max(occurred_at, now - MAX_AGE_S), now)
