# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Conformance tests for the Python appctrl framing and message contract.

These pin the same wire facts the Rust ``sidecar/src/appctrl.rs`` round-trip
tests pin (tools.md section 3): the length-prefixed framing, the 1 MiB cap, the
exact section 3.3 golden frame, and the risk-tier wire spelling. A Python or
Kotlin serializer that fails these would silently break interop, so this is the
Python half of the shared conformance suite (tools.md Appendix D).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from orchestrator import appctrl

# The exact tool.invoke frame from tools.md section 3.3, byte for byte the vector
# the Rust ``tool_invoke_matches_the_spec_shape`` test decodes.
_SPEC_TOOL_INVOKE = json.dumps(
    {
        "type": "tool.invoke",
        "v": 1,
        "id": "msg_01HZA",
        "turn_id": "turn_01HZ",
        "ts": 1751130000.123,
        "invocation_id": "call_abc123",
        "tool": "send_sms",
        "arguments": {"to": "+14155550123", "body": "running 10 late"},
        "risk": "high",
        "requires_confirmation": True,
        "summary": 'Send SMS to +1 415 555 0123: "running 10 late"',
    }
).encode("utf-8")


def test_spec_tool_invoke_frame_decodes() -> None:
    message = appctrl.decode(_SPEC_TOOL_INVOKE)
    assert message["type"] == appctrl.TOOL_INVOKE
    assert message["invocation_id"] == "call_abc123"
    assert message["tool"] == "send_sms"
    assert message["risk"] == "high"
    assert message["requires_confirmation"] is True
    assert message["arguments"]["to"] == "+14155550123"
    assert appctrl.message_version(message) == 1


def test_absent_version_defaults_to_one() -> None:
    # The Rust model defaults ``v`` to 1 when absent; the Python side must match.
    message = appctrl.decode(json.dumps({"type": "caps.report", "granted": []}).encode())
    assert appctrl.message_version(message) == 1


def test_encode_tool_invoke_round_trips_and_maps_risk() -> None:
    # The runtime "med" risk tier must serialize to the wire "medium" spelling.
    frame = appctrl.encode_tool_invoke(
        turn_id="turn_1",
        invocation_id="call_1",
        tool="calendar_write",
        arguments={"title": "Lunch"},
        risk="med",
        requires_confirmation=False,
        summary="Create a calendar event",
    )
    message = appctrl.decode(frame)
    assert message["type"] == appctrl.TOOL_INVOKE
    assert message["risk"] == "medium"
    assert message["v"] == 1
    assert message["turn_id"] == "turn_1"
    assert message["invocation_id"] == "call_1"
    assert message["arguments"] == {"title": "Lunch"}
    # High maps to "high" unchanged.
    high = appctrl.decode(
        appctrl.encode_tool_invoke(
            turn_id="t",
            invocation_id="c",
            tool="send_sms",
            arguments={},
            risk="high",
            requires_confirmation=True,
            summary="s",
        )
    )
    assert high["risk"] == "high"


def test_encode_turn_cancel_carries_reason_and_snake_case() -> None:
    message = appctrl.decode(appctrl.encode_turn_cancel(turn_id="turn_1", reason="barge_in"))
    assert message["type"] == appctrl.TURN_CANCEL
    assert message["reason"] == "barge_in"
    assert message["turn_id"] == "turn_1"


def test_pack_frame_is_big_endian_length_prefixed() -> None:
    payload = b'{"type":"caps.report"}'
    framed = appctrl.pack_frame(payload)
    assert framed[:4] == len(payload).to_bytes(4, "big")
    assert framed[4:] == payload


def test_pack_frame_refuses_oversize_before_writing() -> None:
    with pytest.raises(ValueError, match="1 MiB"):
        appctrl.pack_frame(b"x" * (appctrl.MAX_CTRL_FRAME + 1))


async def test_write_then_read_frame_round_trips() -> None:
    writer = _CollectingWriter()
    payload = json.dumps({"type": "tool.result", "invocation_id": "c", "status": "ok"}).encode()
    await appctrl.write_frame(writer, payload)  # type: ignore[arg-type]

    reader = asyncio.StreamReader()
    reader.feed_data(writer.buffer)
    reader.feed_eof()
    got = await appctrl.read_frame(reader)
    assert got == payload
    # A clean end of stream between frames reads back as None, not an error.
    assert await appctrl.read_frame(reader) is None


async def test_read_frame_refuses_oversize_length_prefix() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data((appctrl.MAX_CTRL_FRAME + 1).to_bytes(4, "big"))
    reader.feed_eof()
    with pytest.raises(ValueError, match="1 MiB"):
        await appctrl.read_frame(reader)


class _CollectingWriter:
    """A stand-in stream writer that records bytes instead of sending them."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        return None
