# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for EchoModelClient, the literal replacement for the old echo behavior."""

from __future__ import annotations

from orchestrator.model.testing import EchoModelClient
from orchestrator.model.types import Completed, ModelMessage, ModelRequest, TextDelta


async def test_echoes_last_user_message() -> None:
    client = EchoModelClient()
    request = ModelRequest(
        model="fast",
        messages=[
            ModelMessage(role="system", content="be nice"),
            ModelMessage(role="user", content="hello world"),
        ],
        tools=[],
    )

    events = [ev async for ev in client.stream(request)]

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text == "hello world"
    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "stop"


async def test_no_user_message_yields_empty_text_and_stops() -> None:
    client = EchoModelClient()
    request = ModelRequest(
        model="fast", messages=[ModelMessage(role="system", content="only system")], tools=[]
    )

    events = [ev async for ev in client.stream(request)]

    assert [e for e in events if isinstance(e, TextDelta)] == []
    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason == "stop"


async def test_the_turn_note_on_the_user_message_is_not_echoed() -> None:
    """It echoes what the user typed, leaving off the note sotto adds after it."""
    client = EchoModelClient()
    request = ModelRequest(
        model="fast",
        messages=[
            ModelMessage(
                role="user",
                content=(
                    "hello world\n\n[sotto: Friday, 2026-08-21, 14:30 PDT. Reply will be spoken.]"
                ),
            ),
        ],
        tools=[],
    )

    events = [ev async for ev in client.stream(request)]

    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "hello world"


async def test_a_turn_note_stored_in_the_earlier_capitalized_form_is_not_echoed() -> None:
    """Stored chats keep the old "[Sotto:" note, so the echo client still strips it."""
    client = EchoModelClient()
    request = ModelRequest(
        model="fast",
        messages=[
            ModelMessage(
                role="user",
                content="hello world\n\n[Sotto: Reply will be shown on screen.]",
            ),
        ],
        tools=[],
    )

    events = [ev async for ev in client.stream(request)]

    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "hello world"
