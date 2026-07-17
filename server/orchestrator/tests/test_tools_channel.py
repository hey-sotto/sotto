# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the phone control channel (:class:`SidecarControlChannel`).

Everything runs against an in-memory :class:`FakeControlStream` that stands in for
the phone: the test scripts the phone's frames and asserts the channel's outbound
frames and the :class:`ToolResult` it returns. No sidecar, no peer, no network.
The flows mirror the tools.md section 3 transcripts (invoke -> result, the
confirmation handshake, timeouts, capability gating, and turn cancellation).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from orchestrator import appctrl
from orchestrator.audit import InMemoryAuditLog
from orchestrator.model.types import ToolCall, ToolSpec
from orchestrator.tools_channel import SidecarControlChannel, turn_scope

_PEER = "d75a3f00000000000000000000000000000000000000000000000000000000e0"


class FakeControlStream:
    """An in-memory control stream: records outbound frames, replays inbound ones."""

    def __init__(self, peer_node_id: str = _PEER) -> None:
        self._peer = peer_node_id
        self.inbound: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()
        self.closed = False

    @property
    def peer_node_id(self) -> str:
        return self._peer

    async def send_frame(self, payload: bytes) -> None:
        if self.closed:
            raise OSError("stream closed")
        self.sent.put_nowait(payload)

    async def recv_frame(self) -> bytes | None:
        return await self.inbound.get()

    async def aclose(self) -> None:
        self.closed = True
        self.inbound.put_nowait(None)

    def push(self, message: dict) -> None:
        """Enqueue one phone-to-Mac frame body (as the sidecar would deliver it)."""
        self.inbound.put_nowait(json.dumps(message).encode("utf-8"))


def _spec(name: str, *, risk: str = "low") -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"{name} tool",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        executor="client",
        risk=risk,  # type: ignore[arg-type]
    )


def _channel(
    stream: FakeControlStream,
    *,
    audit: InMemoryAuditLog | None = None,
    **kwargs: float,
) -> SidecarControlChannel:
    async def attach() -> FakeControlStream:
        return stream

    return SidecarControlChannel(attach, audit=audit, **kwargs)  # type: ignore[arg-type]


async def _next_invoke(stream: FakeControlStream) -> dict:
    """Await and decode the channel's outbound tool.invoke frame."""
    frame = await asyncio.wait_for(stream.sent.get(), 1.0)
    return appctrl.decode(frame)


async def test_non_confirming_tool_round_trips_ok() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    call = ToolCall(id="call_1", name="get_battery", arguments={})
    task = asyncio.create_task(
        channel.invoke(call, _spec("get_battery"), requires_confirmation=False)
    )

    invoke = await _next_invoke(stream)
    assert invoke["type"] == appctrl.TOOL_INVOKE
    assert invoke["invocation_id"] == "call_1"
    assert invoke["requires_confirmation"] is False
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "call_1",
            "status": "ok",
            "output": {"level": 88},
            "error": None,
        }
    )

    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "ok"
    assert result.output == {"level": 88}
    assert result.decision is None
    await channel.aclose()


async def test_confirming_tool_sets_decision_from_confirm_decision() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    call = ToolCall(id="call_2", name="send_sms", arguments={"to": "+1", "body": "hi"})
    task = asyncio.create_task(
        channel.invoke(call, _spec("send_sms", risk="high"), requires_confirmation=True)
    )

    invoke = await _next_invoke(stream)
    turn_id = invoke["turn_id"]
    assert invoke["requires_confirmation"] is True
    # The phone raises the card, the human approves, then the result lands.
    stream.push(
        {
            "type": "tool.confirm_request",
            "turn_id": turn_id,
            "invocation_id": "call_2",
            "prompt": "?",
        }
    )
    stream.push(
        {
            "type": "tool.confirm_decision",
            "turn_id": turn_id,
            "invocation_id": "call_2",
            "decision": "approved",
        }
    )
    stream.push(
        {
            "type": "tool.result",
            "turn_id": turn_id,
            "invocation_id": "call_2",
            "status": "ok",
            "output": {"delivered": True},
            "error": None,
        }
    )

    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "ok"
    # The decision the orchestrator's consent check depends on is carried through.
    assert result.decision == "approved"
    await channel.aclose()


async def test_denied_confirmation_returns_denied() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    call = ToolCall(id="call_3", name="place_call", arguments={"to": "Mom"})
    task = asyncio.create_task(
        channel.invoke(call, _spec("place_call", risk="high"), requires_confirmation=True)
    )
    invoke = await _next_invoke(stream)
    turn_id = invoke["turn_id"]
    stream.push(
        {
            "type": "tool.confirm_decision",
            "turn_id": turn_id,
            "invocation_id": "call_3",
            "decision": "denied",
        }
    )
    stream.push(
        {
            "type": "tool.result",
            "turn_id": turn_id,
            "invocation_id": "call_3",
            "status": "denied",
            "output": None,
            "error": {"code": "user_denied", "message": "declined"},
        }
    )
    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "denied"
    assert result.decision == "denied"
    assert result.error == {"code": "user_denied", "message": "declined"}
    await channel.aclose()


async def test_non_confirming_timeout_synthesizes_timeout_and_cancels_turn() -> None:
    stream = FakeControlStream()
    channel = _channel(stream, tool_timeout=0.05, human_timeout=0.05)
    call = ToolCall(id="call_4", name="get_battery", arguments={})
    task = asyncio.create_task(
        channel.invoke(call, _spec("get_battery"), requires_confirmation=False)
    )
    await _next_invoke(stream)  # consume the tool.invoke

    result = await asyncio.wait_for(task, 2.0)
    assert result.status == "timeout"
    # With no other work pending, the channel cancels the turn (tools.md 3.8).
    cancel = appctrl.decode(await asyncio.wait_for(stream.sent.get(), 1.0))
    assert cancel["type"] == appctrl.TURN_CANCEL
    assert cancel["reason"] == "timeout"
    await channel.aclose()


async def test_confirm_request_extends_past_the_tool_timeout() -> None:
    # A human is on the card, so the orchestrator must not 30 s-timeout them.
    stream = FakeControlStream()
    channel = _channel(stream, tool_timeout=0.05, human_timeout=2.0)
    call = ToolCall(id="call_5", name="send_sms", arguments={})
    task = asyncio.create_task(
        channel.invoke(call, _spec("send_sms", risk="high"), requires_confirmation=True)
    )
    invoke = await _next_invoke(stream)
    turn_id = invoke["turn_id"]
    stream.push(
        {
            "type": "tool.confirm_request",
            "turn_id": turn_id,
            "invocation_id": "call_5",
            "prompt": "?",
        }
    )
    # Wait well past the 0.05 s tool budget before the result arrives.
    await asyncio.sleep(0.2)
    assert not task.done()
    stream.push(
        {
            "type": "tool.result",
            "turn_id": turn_id,
            "invocation_id": "call_5",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "ok"
    await channel.aclose()


async def test_unavailable_when_no_stream_attaches() -> None:
    async def failing_attach() -> FakeControlStream:
        raise ConnectionError("no phone")

    channel = SidecarControlChannel(failing_attach, attach_timeout=0.2)  # type: ignore[arg-type]
    result = await channel.invoke(
        ToolCall(id="c", name="get_battery", arguments={}),
        _spec("get_battery"),
        requires_confirmation=False,
    )
    assert result.status == "unavailable"
    assert result.error is not None
    assert result.error["code"] == "phone_unreachable"


async def test_capability_gate_refuses_ungranted_tool() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    # First invoke attaches the stream and its reader; let it complete so the reader
    # is running to process the caps.report that follows.
    warmup = asyncio.create_task(
        channel.invoke(
            ToolCall(id="w", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(warmup, 1.0)

    # The phone reports it holds alarms but not sms.
    stream.push({"type": "caps.report", "granted": ["alarms"], "shizuku": False})
    granted, _ = await _wait_for_caps(channel, "alarms")
    assert "alarms" in granted

    result = await channel.invoke(
        ToolCall(id="call_6", name="send_sms", arguments={}),
        _spec("send_sms", risk="high"),
        requires_confirmation=True,
    )
    assert result.status == "unavailable"
    assert result.error is not None
    assert result.error["code"] == "permission_missing"
    # No tool.invoke was sent for the refused call (only the warmup one was).
    assert stream.sent.empty()
    await channel.aclose()


async def test_turn_cancel_fails_pending_invocations() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    call = ToolCall(id="call_7", name="get_battery", arguments={})
    with turn_scope("turn_x"):
        task = asyncio.create_task(
            channel.invoke(call, _spec("get_battery"), requires_confirmation=False)
        )
        invoke = await _next_invoke(stream)
        assert invoke["turn_id"] == "turn_x"
    stream.push({"type": "turn.cancel", "turn_id": "turn_x", "reason": "barge_in"})
    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "error"
    assert result.error is not None
    assert result.error["code"] == "turn_cancelled"
    await channel.aclose()


async def test_caps_report_is_cached_per_peer() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    # Force attach with a warmup invoke so the reader task starts.
    warmup = asyncio.create_task(
        channel.invoke(
            ToolCall(id="w", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(warmup, 1.0)

    stream.push({"type": "caps.report", "granted": ["sms", "alarms"], "shizuku": True})
    granted, shizuku = await _wait_for_caps(channel, "sms")
    assert granted == {"sms", "alarms"}
    assert shizuku is True
    await channel.aclose()


async def test_caps_report_is_recorded_in_the_audit_trail() -> None:
    # A live caps.report must append one PermissionGrant snapshot so the
    # permission_grants trail is no longer always empty (tools.md sections 4.3, 7.2).
    audit = InMemoryAuditLog()
    stream = FakeControlStream()
    channel = _channel(stream, audit=audit)
    warmup = asyncio.create_task(
        channel.invoke(
            ToolCall(id="w", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(warmup, 1.0)

    stream.push({"type": "caps.report", "granted": ["sms", "alarms"], "shizuku": True})
    await _wait_for_caps(channel, "sms")

    grants = audit.list_grants().items
    assert len(grants) == 1
    grant = grants[0]
    assert set(grant.granted) == {"sms", "alarms"}
    assert grant.shizuku is True
    assert grant.peer_id == _PEER
    await channel.aclose()


async def test_each_caps_report_appends_a_snapshot() -> None:
    # The trail is the sequence of capability states over time, so every report is
    # recorded rather than deduplicated (tools.md 7.2 PermissionGrant).
    audit = InMemoryAuditLog()
    stream = FakeControlStream()
    channel = _channel(stream, audit=audit)
    warmup = asyncio.create_task(
        channel.invoke(
            ToolCall(id="w", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(warmup, 1.0)

    stream.push({"type": "caps.report", "granted": ["sms"], "shizuku": False})
    await _wait_for_caps(channel, "sms")
    stream.push({"type": "caps.report", "granted": ["sms", "alarms"], "shizuku": True})
    await _wait_for_caps(channel, "alarms")

    assert len(audit.list_grants().items) == 2
    await channel.aclose()


async def test_caps_report_without_an_audit_log_still_caches() -> None:
    # The audit log is optional; a channel built without one still caches caps.
    stream = FakeControlStream()
    channel = _channel(stream)
    warmup = asyncio.create_task(
        channel.invoke(
            ToolCall(id="w", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(warmup, 1.0)
    stream.push({"type": "caps.report", "granted": ["sms"], "shizuku": False})
    granted, _ = await _wait_for_caps(channel, "sms")
    assert granted == {"sms"}
    await channel.aclose()


async def test_caps_report_survives_an_audit_write_failure() -> None:
    # A failing audit write must not tear down the control stream: the caps cache is
    # still updated so the turn's callability is unaffected.
    class _BrokenAudit(InMemoryAuditLog):
        def record_grant(self, record):  # type: ignore[override, no-untyped-def]
            raise RuntimeError("disk is full")

    stream = FakeControlStream()
    channel = _channel(stream, audit=_BrokenAudit())
    warmup = asyncio.create_task(
        channel.invoke(
            ToolCall(id="w", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(warmup, 1.0)

    stream.push({"type": "caps.report", "granted": ["sms"], "shizuku": False})
    granted, _ = await _wait_for_caps(channel, "sms")
    assert granted == {"sms"}
    await channel.aclose()


async def test_summary_truncates_long_arguments() -> None:
    stream = FakeControlStream()
    channel = _channel(stream)
    long_value = "x" * 200
    call = ToolCall(id="call_8", name="send_sms", arguments={"body": long_value})
    task = asyncio.create_task(
        channel.invoke(call, _spec("send_sms", risk="high"), requires_confirmation=True)
    )
    invoke = await _next_invoke(stream)
    summary = invoke["summary"]
    # The long argument is capped and the whole summary stays a short single line.
    assert "..." in summary
    assert len(summary) < 100
    assert "\n" not in summary
    assert long_value not in summary
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "call_8",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(task, 1.0)
    await channel.aclose()


async def test_confirm_request_fires_and_tracks_the_narrator_task() -> None:
    stream = FakeControlStream()
    narrated: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

    async def narrator(invocation_id: str, prompt: str) -> None:
        narrated.put_nowait((invocation_id, prompt))

    async def attach() -> FakeControlStream:
        return stream

    channel = SidecarControlChannel(attach, narrator=narrator)  # type: ignore[arg-type]
    call = ToolCall(id="call_9", name="send_sms", arguments={})
    task = asyncio.create_task(
        channel.invoke(call, _spec("send_sms", risk="high"), requires_confirmation=True)
    )
    invoke = await _next_invoke(stream)
    turn_id = invoke["turn_id"]
    stream.push(
        {
            "type": "tool.confirm_request",
            "turn_id": turn_id,
            "invocation_id": "call_9",
            "prompt": "need your OK",
        }
    )
    invocation_id, prompt = await asyncio.wait_for(narrated.get(), 1.0)
    assert invocation_id == "call_9"
    assert prompt == "need your OK"
    # The task removed itself from the tracking set once it completed.
    for _ in range(100):
        if not channel._narrator_tasks:
            break
        await asyncio.sleep(0.01)
    assert channel._narrator_tasks == set()
    stream.push(
        {
            "type": "tool.result",
            "turn_id": turn_id,
            "invocation_id": "call_9",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    await asyncio.wait_for(task, 1.0)
    await channel.aclose()


async def _wait_for_caps(channel: SidecarControlChannel, key: str) -> tuple[set[str], bool]:
    """Poll until the channel has processed a caps.report containing ``key``."""
    for _ in range(100):
        granted, shizuku = channel.granted_capabilities(_PEER)
        if key in granted:
            return granted, shizuku
        await asyncio.sleep(0.01)
    pytest.fail(f"capability {key!r} was never cached")
