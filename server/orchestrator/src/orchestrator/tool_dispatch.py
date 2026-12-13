# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The production tool dispatcher (agent-loop.md section 8, tools.md section 3).

The agent loop depends only on the :class:`~orchestrator.model.types.ToolDispatcher`
port: dispatch a call, get a :class:`~orchestrator.model.types.ToolResult`, feed it
to the model. :class:`SidecarToolDispatcher` is the port's live implementation. It
splits the two executors the resolved spec distinguishes:

- ``executor == "server"``: the tool runs inside the orchestrator (a Mac-side tool
  such as ``web_search``), through an in-process executor registered by name.
- ``executor == "client"``: the tool runs on the phone. The dispatcher round-trips
  the call over a :class:`ToolChannel`, the port that carries ``tool.invoke`` to the
  phone and awaits its ``tool.result`` across the iroh control stream (tools.md
  section 3). A high-risk call carries ``requires_confirmation`` so the phone gates
  it on human approval before it runs.

Every branch resolves to a terminal ``ToolResult`` rather than raising: a server tool
with no executor, or a client tool with no connected phone, becomes ``unavailable``
so the agent loop can feed the model a tool message and move on instead of failing
the whole turn.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol

from orchestrator.model.types import ToolCall, ToolResult, ToolSpec

type ServerToolFn = Callable[[ToolCall, ToolSpec], Awaitable[ToolResult]]
"""An in-process executor for one server-side tool."""


class ToolChannel(Protocol):
    """The port to phone-side tool execution over the iroh control stream.

    A client tool round-trips through this port: the orchestrator sends
    ``tool.invoke`` and awaits the terminal ``tool.result`` for the same
    ``invocation_id`` (tools.md section 3). The concrete channel is backed by the
    sidecar; tests substitute an in-process fake.
    """

    async def invoke(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        """Round-trip one client tool call to the phone and return its result.

        Arguments:
            call: The decoded tool call the model emitted.
            spec: The resolved spec (executor and risk tier).
            requires_confirmation: Whether the phone must gate the call on a
                recorded human approval before it runs.
            peer_id: The verified peer id of the phone that drove the turn. The call
                runs on that phone only; None means the turn named no phone.
            on_confirm_wait: Called at most once, synchronously and without blocking,
                when the phone raises the first confirmation card for this call, so
                the loop can show that the turn is waiting on a person. A channel that
                never asks for confirmation (and a server tool) never calls it.

        Returns:
            The terminal :class:`ToolResult` the phone reported.
        """
        ...


class SidecarToolDispatcher:
    """A :class:`ToolDispatcher` running server tools in-process and client tools on the phone.

    Arguments:
        server_tools: The in-process executors for server-side tools, keyed by tool
            name. A server call whose name is absent resolves to ``unavailable``.
        channel: The phone control channel for client-side tools, or None when no
            phone is connected (a client call then resolves to ``unavailable``).
    """

    def __init__(
        self,
        *,
        server_tools: Mapping[str, ServerToolFn] | None = None,
        channel: ToolChannel | None = None,
    ) -> None:
        self._server_tools: dict[str, ServerToolFn] = dict(server_tools or {})
        self._channel = channel

    @property
    def channel(self) -> ToolChannel | None:
        """The phone control channel client tools run over, or None without one."""
        return self._channel

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        """Dispatch one tool call to its executor and return the terminal result.

        Arguments:
            call: The decoded tool call the model emitted.
            spec: The resolved spec for the called tool (executor and risk tier).
            requires_confirmation: Whether the call must obtain a recorded human
                approval before it runs, as resolved by the orchestrator.
            peer_id: The verified peer id of the phone that drove the turn, passed to
                the channel so a client tool runs on that phone.
            on_confirm_wait: Called at most once, synchronously and without blocking,
                when the phone raises the first confirmation card for this call, so
                the loop can show that the turn is waiting on a person. A channel that
                never asks for confirmation (and a server tool, which ignores it) never calls it.

        Returns:
            The terminal :class:`ToolResult`, ``unavailable`` when the tool has no
            reachable executor rather than raising.
        """
        if spec.executor == "server":
            executor = self._server_tools.get(call.name)
            if executor is None:
                return ToolResult(
                    status="unavailable",
                    error={
                        "code": "not_implemented",
                        "message": f"server tool {call.name!r} has no in-process executor",
                    },
                )
            return await executor(call, spec)

        if self._channel is None:
            return ToolResult(
                status="unavailable",
                error={
                    "code": "phone_unreachable",
                    "message": "no phone control channel is connected for a client tool",
                },
            )
        return await self._channel.invoke(
            call,
            spec,
            requires_confirmation=requires_confirmation,
            peer_id=peer_id,
            on_confirm_wait=on_confirm_wait,
        )
