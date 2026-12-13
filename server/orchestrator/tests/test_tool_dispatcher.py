# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the production tool dispatcher (agent-loop.md section 8, tools.md section 3).

``SidecarToolDispatcher`` is the ``ToolDispatcher`` the live endpoints use. It runs
a server-side tool in-process through an injected executor and round-trips a
client-side (phone) tool over an injected control channel. Both legs are exercised
here against in-process fakes: no sidecar, no phone, no network.
"""

from __future__ import annotations

from collections.abc import Callable

from orchestrator.model.types import ToolCall, ToolResult, ToolSpec
from orchestrator.tool_dispatch import SidecarToolDispatcher


def _spec(executor: str, *, name: str = "t", risk: str = "low") -> ToolSpec:
    return ToolSpec(name=name, description="d", parameters={}, executor=executor, risk=risk)  # type: ignore[arg-type]


def _call(name: str = "t", **arguments: object) -> ToolCall:
    return ToolCall(id="call-1", name=name, arguments=dict(arguments))


class _RecordingChannel:
    """A ToolChannel that records what it saw and returns a canned result."""

    def __init__(self, result: ToolResult) -> None:
        self.result = result
        self.seen: list[tuple[str, bool]] = []
        self.peers: list[str | None] = []
        self.waits: list[Callable[[], None] | None] = []

    async def invoke(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        self.waits.append(on_confirm_wait)
        self.seen.append((call.name, requires_confirmation))
        self.peers.append(peer_id)
        return self.result


async def test_server_tool_runs_in_process() -> None:
    """A server-executor tool runs through its registered executor and returns ok."""

    async def weather(call: ToolCall, spec: ToolSpec) -> ToolResult:
        return ToolResult(status="ok", output={"temp": "24C"})

    dispatcher = SidecarToolDispatcher(server_tools={"weather": weather})
    result = await dispatcher.dispatch(
        _call("weather"), _spec("server", name="weather"), requires_confirmation=False
    )
    assert result.status == "ok"
    assert result.output == {"temp": "24C"}


async def test_server_tool_without_an_executor_is_unavailable() -> None:
    """A server tool with no registered executor resolves to unavailable, not a crash."""
    dispatcher = SidecarToolDispatcher(server_tools={})
    result = await dispatcher.dispatch(
        _call("web_search"), _spec("server", name="web_search"), requires_confirmation=False
    )
    assert result.status == "unavailable"
    assert result.error is not None


async def test_client_tool_round_trips_over_the_channel() -> None:
    """A client (phone) tool is dispatched over the channel, carrying requires_confirmation."""
    channel = _RecordingChannel(ToolResult(status="ok", output={"sent": True}, decision="approved"))
    dispatcher = SidecarToolDispatcher(channel=channel)
    result = await dispatcher.dispatch(
        _call("send_sms"), _spec("client", name="send_sms", risk="high"), requires_confirmation=True
    )
    assert result.status == "ok"
    assert result.decision == "approved"
    assert channel.seen == [("send_sms", True)]


async def test_client_tool_without_a_channel_is_unavailable() -> None:
    """A client tool with no connected phone channel resolves to unavailable, never a crash."""
    dispatcher = SidecarToolDispatcher(channel=None)
    result = await dispatcher.dispatch(
        _call("send_sms"), _spec("client", name="send_sms"), requires_confirmation=False
    )
    assert result.status == "unavailable"
    assert result.error is not None


async def test_client_tool_passes_the_turns_peer_id_to_the_channel() -> None:
    """The dispatcher hands the turn's peer id to the channel unchanged."""
    channel = _RecordingChannel(ToolResult(status="ok", output={}))
    dispatcher = SidecarToolDispatcher(channel=channel)
    await dispatcher.dispatch(
        _call("get_battery"),
        _spec("client", name="get_battery"),
        requires_confirmation=False,
        peer_id="p1",
    )
    await dispatcher.dispatch(
        _call("get_battery"), _spec("client", name="get_battery"), requires_confirmation=False
    )
    assert channel.peers == ["p1", None]


async def test_dispatcher_forwards_on_confirm_wait_to_the_channel() -> None:
    """The callback reaches the channel unchanged, and is None when not given."""
    channel = _RecordingChannel(ToolResult(status="ok", output={}))
    dispatcher = SidecarToolDispatcher(channel=channel)

    def hook() -> None:
        pass

    await dispatcher.dispatch(
        _call("send_sms"),
        _spec("client", name="send_sms", risk="high"),
        requires_confirmation=True,
        on_confirm_wait=hook,
    )
    await dispatcher.dispatch(
        _call("send_sms"),
        _spec("client", name="send_sms", risk="high"),
        requires_confirmation=True,
    )
    assert channel.waits == [hook, None]


async def test_server_tool_dispatch_accepts_and_ignores_on_confirm_wait() -> None:
    """A server tool never waits on a human, so the callback is accepted and never called."""
    calls: list[int] = []

    async def weather(call: ToolCall, spec: ToolSpec) -> ToolResult:
        return ToolResult(status="ok", output={})

    dispatcher = SidecarToolDispatcher(server_tools={"weather": weather})
    result = await dispatcher.dispatch(
        _call("weather"),
        _spec("server", name="weather"),
        requires_confirmation=False,
        on_confirm_wait=lambda: calls.append(1),
    )
    assert result.status == "ok"
    assert calls == []
