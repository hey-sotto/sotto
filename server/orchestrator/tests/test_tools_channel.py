# SPDX-License-Identifier: AGPL-3.0-only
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
from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest

from orchestrator import appctrl
from orchestrator.audit import InMemoryAuditLog
from orchestrator.model.types import ToolCall, ToolSpec
from orchestrator.sidecar import SidecarTimeoutError, SidecarUnavailableError
from orchestrator.tools_channel import (
    SidecarControlChannel,
    current_turn_id,
    iterate_in_turn_scope,
    turn_scope,
)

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


class ScriptedAttacher:
    """Stands in for the sidecar's ``control.attach``: each call takes the next item.

    An item is a stream to hand over or an exception to raise. With nothing queued
    a call waits, as an attach does while no phone has opened a stream.
    """

    def __init__(self, *items: FakeControlStream | BaseException) -> None:
        self.items: asyncio.Queue[FakeControlStream | BaseException] = asyncio.Queue()
        self.calls = 0
        for item in items:
            self.items.put_nowait(item)

    async def __call__(self) -> FakeControlStream:
        self.calls += 1
        item = await self.items.get()
        if isinstance(item, BaseException):
            raise item
        return item


async def _channel(
    *streams: FakeControlStream,
    audit: InMemoryAuditLog | None = None,
    narrator: Callable[[str, str], Awaitable[None]] | None = None,
    **kwargs: float,
) -> SidecarControlChannel:
    """Build a started channel whose attach loop hands over ``streams`` in order."""
    channel = SidecarControlChannel(
        ScriptedAttacher(*streams),  # type: ignore[arg-type]
        audit=audit,
        narrator=narrator,
        **kwargs,
    )
    await channel.start()
    return channel


async def _wait_for(condition: Callable[[], bool], what: str) -> None:
    """Poll until ``condition`` holds, failing the test after a second."""
    for _ in range(100):
        if condition():
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"timed out waiting for {what}")


async def _next_invoke(stream: FakeControlStream) -> dict:
    """Await and decode the channel's outbound tool.invoke frame."""
    frame = await asyncio.wait_for(stream.sent.get(), 1.0)
    return appctrl.decode(frame)


async def test_non_confirming_tool_round_trips_ok() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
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
    channel = await _channel(stream)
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
    channel = await _channel(stream)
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
    channel = await _channel(stream, tool_timeout=0.05, human_timeout=0.05)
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
    channel = await _channel(stream, tool_timeout=0.05, human_timeout=2.0)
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


async def test_invoke_calls_on_confirm_wait_once_when_confirm_request_arrives() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream, tool_timeout=0.05, human_timeout=2.0)
    waits: list[int] = []
    call = ToolCall(id="call_w", name="send_sms", arguments={})
    task = asyncio.create_task(
        channel.invoke(
            call,
            _spec("send_sms", risk="high"),
            requires_confirmation=True,
            on_confirm_wait=lambda: waits.append(1),
        )
    )
    invoke = await _next_invoke(stream)
    turn_id = invoke["turn_id"]
    assert waits == []
    for _ in range(2):
        stream.push(
            {
                "type": "tool.confirm_request",
                "turn_id": turn_id,
                "invocation_id": "call_w",
                "prompt": "?",
            }
        )
    await _wait_for(lambda: bool(waits), "the confirm wait callback")
    await asyncio.sleep(0.05)
    assert waits == [1]
    stream.push(
        {
            "type": "tool.result",
            "turn_id": turn_id,
            "invocation_id": "call_w",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    assert (await asyncio.wait_for(task, 1.0)).status == "ok"
    await channel.aclose()


async def test_invoke_without_confirmation_never_calls_on_confirm_wait() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
    waits: list[int] = []
    call = ToolCall(id="call_n", name="get_battery", arguments={})
    task = asyncio.create_task(
        channel.invoke(
            call,
            _spec("get_battery"),
            requires_confirmation=False,
            on_confirm_wait=lambda: waits.append(1),
        )
    )
    invoke = await _next_invoke(stream)
    stream.push(_ok_result(invoke))
    assert (await asyncio.wait_for(task, 1.0)).status == "ok"
    assert waits == []
    await channel.aclose()


async def test_a_raising_on_confirm_wait_does_not_break_the_reader() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream, tool_timeout=0.05, human_timeout=2.0)

    def boom() -> None:
        raise RuntimeError("boom")

    call = ToolCall(id="call_b", name="send_sms", arguments={})
    task = asyncio.create_task(
        channel.invoke(
            call,
            _spec("send_sms", risk="high"),
            requires_confirmation=True,
            on_confirm_wait=boom,
        )
    )
    invoke = await _next_invoke(stream)
    turn_id = invoke["turn_id"]
    stream.push(
        {
            "type": "tool.confirm_request",
            "turn_id": turn_id,
            "invocation_id": "call_b",
            "prompt": "?",
        }
    )
    await asyncio.sleep(0.1)
    stream.push(
        {
            "type": "tool.result",
            "turn_id": turn_id,
            "invocation_id": "call_b",
            "status": "ok",
            "output": {},
            "error": None,
        }
    )
    assert (await asyncio.wait_for(task, 1.0)).status == "ok"
    await channel.aclose()


async def test_unavailable_when_no_stream_attaches() -> None:
    attacher = ScriptedAttacher(*(ConnectionError("no phone") for _ in range(50)))
    channel = SidecarControlChannel(
        attacher,  # type: ignore[arg-type]
        attach_timeout=0.2,
        retry_initial=0.01,
        retry_max=0.01,
    )
    await channel.start()
    result = await channel.invoke(
        ToolCall(id="c", name="get_battery", arguments={}),
        _spec("get_battery"),
        requires_confirmation=False,
    )
    assert result.status == "unavailable"
    assert result.error is not None
    assert result.error["code"] == "phone_unreachable"
    await channel.aclose()


async def test_capability_gate_refuses_ungranted_tool() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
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


async def _warm(stream: FakeControlStream, channel: SidecarControlChannel) -> None:
    """Attach the stream and start its reader with one throwaway call."""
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


async def test_requestable_capability_round_trips_instead_of_permission_missing() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
    await _warm(stream, channel)

    stream.push(
        {
            "type": "caps.report",
            "granted": ["alarms"],
            "requestable": ["phone_call"],
            "shizuku": False,
        }
    )
    granted, _ = await _wait_for_caps(channel, "phone_call")
    assert "phone_call" in granted

    task = asyncio.create_task(
        channel.invoke(
            ToolCall(id="call_pc", name="place_call", arguments={}),
            _spec("place_call", risk="high"),
            requires_confirmation=False,
        )
    )
    invoke = await _next_invoke(stream)
    assert invoke["invocation_id"] == "call_pc"
    stream.push(
        {
            "type": "tool.result",
            "turn_id": invoke["turn_id"],
            "invocation_id": "call_pc",
            "status": "error",
            "output": None,
            "error": {"code": "permission_missing", "message": "allow calls to continue"},
        }
    )
    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "error"
    await channel.aclose()


async def test_malformed_requestable_is_ignored() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
    await _warm(stream, channel)

    stream.push({"type": "caps.report", "granted": ["alarms"], "requestable": "phone_call"})
    await _wait_for_caps(channel, "alarms")
    stream.push(
        {"type": "caps.report", "granted": ["alarms"], "requestable": [7, None, "phone_call"]}
    )
    granted, _ = await _wait_for_caps(channel, "phone_call")
    assert granted == {"alarms", "phone_call"}
    await channel.aclose()


async def test_requestable_is_not_written_to_the_audit_trail() -> None:
    audit = InMemoryAuditLog()
    stream = FakeControlStream()
    channel = await _channel(stream, audit=audit)
    await _warm(stream, channel)

    stream.push(
        {
            "type": "caps.report",
            "granted": ["alarms"],
            "requestable": ["phone_call", "alarms"],
            "shizuku": False,
        }
    )
    await _wait_for_caps(channel, "phone_call")
    grants = audit.list_grants().items
    assert len(grants) == 1
    assert set(grants[0].granted) == {"alarms"}
    await channel.aclose()


async def test_turn_cancel_fails_pending_invocations() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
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
    channel = await _channel(stream)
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
    channel = await _channel(stream, audit=audit)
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
    channel = await _channel(stream, audit=audit)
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
    channel = await _channel(stream)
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
    channel = await _channel(stream, audit=_BrokenAudit())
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
    channel = await _channel(stream)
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

    channel = await _channel(stream, narrator=narrator)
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


# --- The eager attach loop (one attach always pending, newest stream per peer) ---

_OTHER_PEER = "e0" + "11" * 31


def _ok_result(invoke: dict) -> dict:
    """The phone's ``tool.result`` answering ``invoke`` with ok."""
    return {
        "type": "tool.result",
        "turn_id": invoke["turn_id"],
        "invocation_id": invoke["invocation_id"],
        "status": "ok",
        "output": {},
        "error": None,
    }


async def _round_trip(
    channel: SidecarControlChannel,
    stream: FakeControlStream,
    call_id: str,
    *,
    peer_id: str | None = None,
) -> str:
    """Invoke one tool, answer it on ``stream``, and return the result status."""
    task = asyncio.create_task(
        channel.invoke(
            ToolCall(id=call_id, name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
            peer_id=peer_id,
        )
    )
    invoke = await _next_invoke(stream)
    assert invoke["invocation_id"] == call_id
    stream.push(_ok_result(invoke))
    result = await asyncio.wait_for(task, 1.0)
    return result.status


async def test_channel_attaches_before_first_invoke() -> None:
    """Starting the channel attaches at once, and keeps a further attach pending."""
    stream = FakeControlStream()
    attacher = ScriptedAttacher(stream)
    channel = SidecarControlChannel(attacher, attach_timeout=0.01)  # type: ignore[arg-type]
    await channel.start()
    try:
        assert channel.running
        await _wait_for(lambda: channel.peers == (_PEER,), "the stream to attach")
        # The loop is already waiting for the next stream, with no invoke yet.
        await _wait_for(lambda: attacher.calls == 2, "the next attach to be pending")
        # A first invoke needs no attach of its own, even with a tiny attach budget.
        assert await _round_trip(channel, stream, "first") == "ok"
    finally:
        await channel.aclose()
    assert not channel.running
    assert stream.closed


async def test_newer_stream_replaces_older_for_same_peer() -> None:
    """A phone that reconnects gets its new stream used, and the old one closed."""
    old = FakeControlStream()
    new = FakeControlStream()
    attacher = ScriptedAttacher(old)
    channel = SidecarControlChannel(attacher)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _wait_for(lambda: channel.peers == (_PEER,), "the first stream")
        attacher.items.put_nowait(new)
        await _wait_for(lambda: old.closed, "the older stream to close")
        assert channel.peers == (_PEER,)

        assert await _round_trip(channel, new, "after") == "ok"
        assert old.sent.empty()
    finally:
        await channel.aclose()


async def test_an_invocation_on_a_replaced_stream_resolves_unreachable_at_once() -> None:
    """A call in flight on a stream a reconnect replaced fails fast (tools.md 3.1).

    The phone that reconnected cannot answer a call sent on its old stream, so the
    call must not sit out the 120 s human budget waiting for one.
    """
    old = FakeControlStream()
    new = FakeControlStream()
    attacher = ScriptedAttacher(old)
    card_raised = asyncio.Event()

    async def narrator(_invocation_id: str, _prompt: str) -> None:
        card_raised.set()

    channel = SidecarControlChannel(attacher, narrator=narrator)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _wait_for(lambda: channel.peers == (_PEER,), "the first stream")
        task = asyncio.create_task(
            channel.invoke(
                ToolCall(id="inflight", name="send_sms", arguments={}),
                _spec("send_sms", risk="high"),
                requires_confirmation=True,
            )
        )
        invoke = await _next_invoke(old)
        old.push({**_ok_result(invoke), "type": "tool.confirm_request", "prompt": "?"})
        # The channel has taken the confirm request (the narrator fires only then),
        # so the call is on the 120 s human budget when its stream is replaced.
        await asyncio.wait_for(card_raised.wait(), 1.0)

        attacher.items.put_nowait(new)
        result = await asyncio.wait_for(task, 1.0)

        assert result.status == "unavailable"
        assert result.error is not None
        assert result.error["code"] == "phone_unreachable"
        # A late answer on the new stream for the old call is not misrouted.
        new.push(_ok_result(invoke))
        assert await _round_trip(channel, new, "after") == "ok"
    finally:
        await channel.aclose()


async def test_streams_queued_back_to_back_keep_only_the_newest() -> None:
    """Streams the sidecar queued while nobody attached: the older ones are closed."""
    stale = [FakeControlStream() for _ in range(3)]
    live = FakeControlStream()
    channel = await _channel(*stale, live)
    try:
        await _wait_for(lambda: all(s.closed for s in stale), "the stale streams to close")
        assert channel.peers == (_PEER,)
        assert not live.closed
        assert await _round_trip(channel, live, "live") == "ok"
    finally:
        await channel.aclose()
    assert live.closed


async def test_a_second_peer_keeps_the_first_peers_stream() -> None:
    """Streams are per peer: a second phone does not close the first one's stream."""
    first = FakeControlStream()
    second = FakeControlStream(peer_node_id=_OTHER_PEER)
    channel = await _channel(first, second)
    try:
        await _wait_for(lambda: len(channel.peers) == 2, "both streams")
        assert not first.closed
        assert await _round_trip(channel, second, "named", peer_id=_OTHER_PEER) == "ok"
        assert first.sent.empty()
    finally:
        await channel.aclose()


async def test_a_frame_only_reaches_invocations_on_its_own_stream() -> None:
    """Another peer cannot answer, approve, or cancel a call sent to this phone."""
    target = FakeControlStream(peer_node_id=_OTHER_PEER)
    other = FakeControlStream()
    channel = await _channel(other, target, tool_timeout=0.3)
    try:
        await _wait_for(lambda: len(channel.peers) == 2, "both streams")
        task = asyncio.create_task(
            channel.invoke(
                ToolCall(id="mine", name="send_sms", arguments={}),
                _spec("send_sms", risk="high"),
                requires_confirmation=True,
                peer_id=_OTHER_PEER,
            )
        )
        invoke = await _next_invoke(target)
        other.push({**_ok_result(invoke), "type": "tool.confirm_decision", "decision": "approved"})
        other.push(_ok_result(invoke))
        other.push({"type": "turn.cancel", "turn_id": invoke["turn_id"], "reason": "barge_in"})
        await asyncio.sleep(0.05)
        assert not task.done()

        target.push({**_ok_result(invoke), "type": "tool.confirm_decision", "decision": "denied"})
        target.push({**_ok_result(invoke), "status": "denied"})
        result = await asyncio.wait_for(task, 1.0)
        assert result.status == "denied"
        assert result.decision == "denied"
    finally:
        await channel.aclose()


async def test_control_reattaches_after_sidecar_restart() -> None:
    """A sidecar restart drops the stream and fails attaches; the loop comes back."""
    before = FakeControlStream()
    after = FakeControlStream()
    attacher = ScriptedAttacher(before)
    channel = SidecarControlChannel(
        attacher,  # type: ignore[arg-type]
        attach_timeout=0.05,
        retry_initial=0.01,
        retry_max=0.02,
    )
    await channel.start()
    try:
        await _wait_for(lambda: channel.peers == (_PEER,), "the first stream")

        # The sidecar goes away: the live stream ends, the pending attach dies with
        # it, and attaches fail every way a restarting sidecar can make them fail.
        before.inbound.put_nowait(None)
        for exc in (
            SidecarUnavailableError("sidecar closed the stream before responding"),
            SidecarUnavailableError("could not connect to sidecar"),
            SidecarTimeoutError("the sidecar did not answer"),
            ConnectionResetError("reset"),
        ):
            attacher.items.put_nowait(exc)
        await _wait_for(lambda: channel.peers == (), "the dead stream to drop")
        unreachable = await channel.invoke(
            ToolCall(id="gap", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
        assert unreachable.status == "unavailable"

        attacher.items.put_nowait(after)
        await _wait_for(lambda: channel.peers == (_PEER,), "the stream after the restart")
        assert channel.running
        assert await _round_trip(channel, after, "back") == "ok"
    finally:
        await channel.aclose()


def _refused() -> SidecarUnavailableError:
    """The client's error when nothing listens on the socket (connection refused)."""
    try:
        raise ConnectionRefusedError(61, "Connection refused")
    except ConnectionRefusedError as cause:
        error = SidecarUnavailableError("could not connect to sidecar")
        error.__cause__ = cause
        return error


def _missing_socket() -> SidecarUnavailableError:
    """The client's error when the socket file does not exist."""
    error = SidecarUnavailableError("could not connect to sidecar")
    error.__cause__ = FileNotFoundError(2, "No such file or directory")
    return error


@pytest.mark.parametrize(
    "failure",
    [_refused(), _missing_socket(), ConnectionRefusedError(61, "Connection refused")],
    ids=["refused", "missing-socket", "raw-refused"],
)
async def test_invoke_fails_at_once_when_the_sidecar_is_unreachable(
    failure: BaseException,
) -> None:
    """With no sidecar to attach through, a call does not sit out the attach budget."""
    attacher = ScriptedAttacher(failure)
    # A long backoff keeps the loop asleep after the failure, as it would be.
    channel = SidecarControlChannel(
        attacher,  # type: ignore[arg-type]
        attach_timeout=5.0,
        retry_initial=60.0,
    )
    await channel.start()
    try:
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await asyncio.wait_for(
            channel.invoke(
                ToolCall(id="down", name="get_battery", arguments={}),
                _spec("get_battery"),
                requires_confirmation=False,
            ),
            2.0,
        )
        assert loop.time() - started < 1.0
        assert result.status == "unavailable"
        assert result.error is not None
        assert result.error["code"] == "phone_unreachable"
        assert attacher.calls == 1
    finally:
        await channel.aclose()


async def test_invoke_waits_for_the_phone_while_the_sidecar_is_up() -> None:
    """With the sidecar up and no phone yet, a call waits and takes the phone that attaches."""
    stream = FakeControlStream()
    attacher = ScriptedAttacher()  # The attach is pending: the sidecar is up.
    channel = SidecarControlChannel(attacher, attach_timeout=5.0)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _wait_for(lambda: attacher.calls == 1, "the attach to be pending")
        task = asyncio.create_task(
            channel.invoke(
                ToolCall(id="late", name="get_battery", arguments={}),
                _spec("get_battery"),
                requires_confirmation=False,
            )
        )
        await asyncio.sleep(0.2)
        assert not task.done()

        attacher.items.put_nowait(stream)
        invoke = await _next_invoke(stream)
        stream.push(_ok_result(invoke))
        result = await asyncio.wait_for(task, 1.0)
        assert result.status == "ok"
    finally:
        await channel.aclose()


async def test_invoke_waits_again_once_the_sidecar_is_back() -> None:
    """A failed reach is forgotten when the next attempt starts and stays pending."""
    attacher = ScriptedAttacher(_refused())
    channel = SidecarControlChannel(
        attacher,  # type: ignore[arg-type]
        attach_timeout=0.3,
        retry_initial=0.01,
    )
    await channel.start()
    try:
        # The retry is pending with nothing queued: the sidecar answered this time.
        await _wait_for(lambda: attacher.calls == 2, "the retry to be pending")
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await channel.invoke(
            ToolCall(id="wait", name="get_battery", arguments={}),
            _spec("get_battery"),
            requires_confirmation=False,
        )
        assert loop.time() - started >= 0.25
        assert result.status == "unavailable"
    finally:
        await channel.aclose()


async def test_caps_report_cached_on_connect() -> None:
    """The phone's opening caps.report is read and audited when the stream attaches."""
    audit = InMemoryAuditLog()
    stream = FakeControlStream()
    # The phone writes caps.report first: QUIC hides its stream until it does.
    stream.push({"type": "caps.report", "granted": ["alarms"], "shizuku": True})
    channel = await _channel(stream, audit=audit)
    try:
        granted, shizuku = await _wait_for_caps(channel, "alarms")
        assert granted == {"alarms"}
        assert shizuku is True
        # No invoke has run, yet the only phone's caps are known and recorded.
        assert channel.granted_capabilities() == ({"alarms"}, True)
        grants = audit.list_grants().items
        assert len(grants) == 1
        assert grants[0].peer_id == _PEER
    finally:
        await channel.aclose()


async def test_iterate_in_turn_scope_binds_each_step_and_never_the_consumer() -> None:
    """A streamed body sees the turn id on every step; its consumer never does."""
    seen: list[str | None] = []
    closed_in_scope: list[str | None] = []

    async def body() -> AsyncGenerator[int]:
        try:
            for item in range(3):
                seen.append(current_turn_id())
                yield item
        finally:
            closed_in_scope.append(current_turn_id())

    consumer: list[str | None] = []
    scoped = iterate_in_turn_scope(body(), "turn-0123456789")
    async for _item in scoped:
        consumer.append(current_turn_id())
        if len(consumer) == 2:
            break
    await scoped.aclose()

    assert seen == ["turn-0123456789", "turn-0123456789"]
    assert consumer == [None, None]
    assert closed_in_scope == ["turn-0123456789"]
    assert current_turn_id() is None


async def test_iterate_in_turn_scope_resets_when_the_consumer_is_cancelled_mid_step() -> None:
    """A client disconnect cancels the consumer inside a step; nothing leaks out."""
    in_step = asyncio.Event()
    body_saw: list[str | None] = []
    after_cancel: list[str | None] = []

    async def body() -> AsyncGenerator[int]:
        try:
            yield 0
            in_step.set()
            await asyncio.Event().wait()  # A step that never finishes on its own.
            yield 1
        finally:
            body_saw.append(current_turn_id())

    async def consume() -> None:
        try:
            async for _item in iterate_in_turn_scope(body(), "turn-0123456789"):
                pass
        except asyncio.CancelledError:
            after_cancel.append(current_turn_id())
            raise

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(in_step.wait(), 1.0)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer

    assert body_saw == ["turn-0123456789"]  # The body unwound inside the scope.
    assert after_cancel == [None]  # The consumer's context was reset.
    assert current_turn_id() is None  # The outer context never saw the id.


async def test_a_fast_failed_invoke_wakes_the_attach_retry() -> None:
    """A call that finds the sidecar down retries the attach now, not after the backoff.

    The call itself still fails at once; a sidecar that has come back is then picked
    up by the woken retry, so the next call goes through without waiting out a
    backoff of up to 30 s.
    """
    attacher = ScriptedAttacher(_refused())
    channel = SidecarControlChannel(
        attacher,  # type: ignore[arg-type]
        attach_timeout=5.0,
        retry_initial=60.0,
    )
    await channel.start()
    try:
        await _wait_for(lambda: attacher.calls == 1, "the refused attach")
        loop = asyncio.get_running_loop()
        started = loop.time()
        down = await asyncio.wait_for(
            channel.invoke(
                ToolCall(id="down", name="get_battery", arguments={}),
                _spec("get_battery"),
                requires_confirmation=False,
            ),
            2.0,
        )
        assert loop.time() - started < 1.0
        assert down.status == "unavailable"

        # The sidecar is back, and a phone stream is ready to attach through it.
        stream = FakeControlStream()
        attacher.items.put_nowait(stream)
        await _wait_for(lambda: channel.peers == (_PEER,), "the woken retry to attach")
        # The refused attach, the woken retry, and the next attach kept pending.
        assert attacher.calls == 3
        assert await _round_trip(channel, stream, "back") == "ok"
    finally:
        await channel.aclose()


# --- Per-turn phone routing (#439): a call goes to the phone that drove the turn ---


async def _invoke(
    channel: SidecarControlChannel,
    call_id: str = "call_1",
    *,
    peer_id: str | None = None,
    tool: str = "get_battery",
):
    return await channel.invoke(
        ToolCall(id=call_id, name=tool, arguments={}),
        _spec(tool),
        requires_confirmation=False,
        peer_id=peer_id,
    )


async def _two_phones(
    **kwargs: float,
) -> tuple[SidecarControlChannel, FakeControlStream, FakeControlStream]:
    a = FakeControlStream()
    b = FakeControlStream(peer_node_id=_OTHER_PEER)
    channel = await _channel(a, b, **kwargs)
    await _wait_for(lambda: len(channel.peers) == 2, "both streams")
    return channel, a, b


async def test_call_naming_a_reaches_a_and_not_b_even_when_b_is_newest() -> None:
    channel, a, b = await _two_phones()
    try:
        assert await _round_trip(channel, a, "to_a", peer_id=_PEER) == "ok"
        assert b.sent.empty()
    finally:
        await channel.aclose()


async def test_call_naming_b_reaches_b_and_not_a() -> None:
    channel, a, b = await _two_phones()
    try:
        assert await _round_trip(channel, b, "to_b", peer_id=_OTHER_PEER) == "ok"
        assert a.sent.empty()
    finally:
        await channel.aclose()


async def test_call_naming_an_unattached_peer_is_unreachable_and_sends_nothing() -> None:
    channel, a, b = await _two_phones(attach_timeout=0.05)
    try:
        result = await _invoke(channel, peer_id="ff" * 32)
        assert result.status == "unavailable"
        assert (result.error or {}).get("code") == "phone_unreachable"
        assert a.sent.empty()
        assert b.sent.empty()
    finally:
        await channel.aclose()


async def test_call_with_no_peer_id_goes_to_the_only_attached_phone() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
    try:
        assert await _round_trip(channel, stream, "solo") == "ok"
    finally:
        await channel.aclose()


async def test_call_with_no_peer_id_and_two_phones_is_refused_and_sends_nothing() -> None:
    channel, a, b = await _two_phones()
    try:
        result = await _invoke(channel)
        assert result.status == "unavailable"
        error = result.error or {}
        assert error.get("code") == "phone_unreachable"
        assert "did not name a phone" in error.get("message", "")
        assert a.sent.empty()
        assert b.sent.empty()
    finally:
        await channel.aclose()


async def test_call_with_no_peer_id_and_no_phone_waits_then_is_unreachable() -> None:
    channel = await _channel(attach_timeout=0.05)
    try:
        result = await _invoke(channel)
        assert result.status == "unavailable"
        assert (result.error or {}).get("code") == "phone_unreachable"
    finally:
        await channel.aclose()


async def test_call_waits_the_attach_budget_for_the_named_peer() -> None:
    first = FakeControlStream()
    late = FakeControlStream(peer_node_id=_OTHER_PEER)
    attacher = ScriptedAttacher(first)
    channel = SidecarControlChannel(attacher, attach_timeout=1.0)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _wait_for(lambda: channel.peers == (_PEER,), "the first phone")
        task = asyncio.create_task(_invoke(channel, peer_id=_OTHER_PEER))
        await asyncio.sleep(0.05)
        assert not task.done()
        attacher.items.put_nowait(late)
        invoke = await _next_invoke(late)
        late.push(_ok_result(invoke))
        assert (await asyncio.wait_for(task, 1.0)).status == "ok"
        assert first.sent.empty()
    finally:
        await channel.aclose()


async def test_caps_from_the_newest_phone_do_not_satisfy_a_call_to_the_target() -> None:
    channel, a, b = await _two_phones()
    try:
        a.push({"type": "caps.report", "granted": ["alarms"], "shizuku": False})
        b.push({"type": "caps.report", "granted": ["sms"], "shizuku": False})
        await _wait_for(
            lambda: (
                channel.granted_capabilities(_PEER)[0] == {"alarms"}
                and channel.granted_capabilities(_OTHER_PEER)[0] == {"sms"}
            ),
            "both caps reports",
        )
        result = await _invoke(channel, peer_id=_PEER, tool="send_sms")
        assert result.status == "unavailable"
        assert (result.error or {}).get("code") == "permission_missing"
        assert a.sent.empty()
        assert b.sent.empty()
    finally:
        await channel.aclose()


async def test_granted_capabilities_none_one_many_rule() -> None:
    a = FakeControlStream()
    b = FakeControlStream(peer_node_id=_OTHER_PEER)
    channel = await _channel(a, attach_timeout=0.05)
    try:
        assert channel.granted_capabilities() == (set(), False)
        await _wait_for(lambda: channel.peers == (_PEER,), "phone a")
        a.push({"type": "caps.report", "granted": ["sms"], "shizuku": True})
        await _wait_for(lambda: channel.granted_capabilities(_PEER)[0] == {"sms"}, "caps a")
        assert channel.granted_capabilities() == ({"sms"}, True)
        channel._attacher.items.put_nowait(b)  # type: ignore[attr-defined]
        await _wait_for(lambda: len(channel.peers) == 2, "phone b")
        b.push({"type": "caps.report", "granted": ["alarms"], "shizuku": False})
        await _wait_for(lambda: channel.granted_capabilities(_OTHER_PEER)[0] == {"alarms"}, "b")
        assert channel.granted_capabilities() == (set(), False)
        assert channel.granted_capabilities(_PEER) == ({"sms"}, True)
        assert channel.granted_capabilities(_OTHER_PEER) == ({"alarms"}, False)
    finally:
        await channel.aclose()


async def test_reconnecting_named_phone_replaces_its_own_stream_and_gets_the_call() -> None:
    old = FakeControlStream()
    other = FakeControlStream(peer_node_id=_OTHER_PEER)
    new = FakeControlStream()
    # ``other`` attaches last, so it is the newest stream; the named phone must still win.
    channel = await _channel(old, new, other)
    try:
        await _wait_for(lambda: old.closed, "the old stream to be replaced")
        await _wait_for(lambda: channel.peers == (_PEER, _OTHER_PEER), "the newest attach")
        assert await _round_trip(channel, new, "again", peer_id=_PEER) == "ok"
        assert other.sent.empty()
    finally:
        await channel.aclose()


async def test_timeout_turn_cancel_goes_only_to_the_named_phone() -> None:
    channel, a, b = await _two_phones(tool_timeout=0.05)
    try:
        result = await _invoke(channel, peer_id=_PEER)
        assert result.status == "timeout"
        assert (await _next_invoke(a))["type"] == appctrl.TOOL_INVOKE
        assert (await _next_invoke(a))["type"] == appctrl.TURN_CANCEL
        assert b.sent.empty()
    finally:
        await channel.aclose()


async def test_blank_peer_id_behaves_like_no_peer_id() -> None:
    stream = FakeControlStream()
    channel = await _channel(stream)
    try:
        assert await _round_trip(channel, stream, "blank", peer_id="") == "ok"
        other = FakeControlStream(peer_node_id=_OTHER_PEER)
        channel._attacher.items.put_nowait(other)  # type: ignore[attr-defined]
        await _wait_for(lambda: len(channel.peers) == 2, "second phone")
        result = await _invoke(channel, peer_id="  ")
        assert (result.error or {}).get("code") == "phone_unreachable"
        assert "did not name a phone" in (result.error or {}).get("message", "")
        assert stream.sent.empty()
        assert other.sent.empty()
    finally:
        await channel.aclose()


async def test_blank_peer_id_with_no_phone_does_not_wait_for_a_later_phone() -> None:
    late = FakeControlStream()
    attacher = ScriptedAttacher()
    channel = SidecarControlChannel(attacher, attach_timeout=1.0)  # type: ignore[arg-type]
    await channel.start()
    try:
        task = asyncio.create_task(_invoke(channel, peer_id=""))
        await asyncio.sleep(0.05)
        attacher.items.put_nowait(late)
        # Same as None: a first phone ending the wait, then the only-phone rule applies.
        invoke = await _next_invoke(late)
        late.push(_ok_result(invoke))
        assert (await asyncio.wait_for(task, 1.0)).status == "ok"
    finally:
        await channel.aclose()


async def test_closing_the_channel_ends_a_wait_for_a_named_phone_promptly() -> None:
    channel = await _channel(attach_timeout=5.0)
    task = asyncio.create_task(_invoke(channel, peer_id=_PEER))
    await _wait_for(lambda: bool(channel._attach_waiters), "the call to wait")
    await channel.aclose()
    result = await asyncio.wait_for(task, 1.0)
    assert result.status == "unavailable"
    assert (result.error or {}).get("code") == "phone_unreachable"
    assert not channel._attach_waiters


async def test_attach_waiters_are_empty_after_a_cancelled_waiting_call() -> None:
    channel = await _channel(attach_timeout=5.0)
    try:
        task = asyncio.create_task(_invoke(channel, peer_id=_PEER))
        await _wait_for(lambda: bool(channel._attach_waiters), "the call to wait")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not channel._attach_waiters
    finally:
        await channel.aclose()


async def test_attach_waiters_are_empty_after_a_timed_out_wait() -> None:
    channel = await _channel(attach_timeout=0.05)
    try:
        result = await _invoke(channel, peer_id=_PEER)
        assert (result.error or {}).get("code") == "phone_unreachable"
        assert not channel._attach_waiters
    finally:
        await channel.aclose()
