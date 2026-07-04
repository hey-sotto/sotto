# SPDX-License-Identifier: AGPL-3.0-or-later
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
