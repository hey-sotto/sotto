# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The phone control channel: the live :class:`ToolChannel` over the iroh stream.

:class:`SidecarControlChannel` is the production implementation of the
:class:`~orchestrator.tool_dispatch.ToolChannel` port. It owns one attached
tool-control stream to the phone (tools.md section 3), speaks the length-prefixed
appctrl framing (:mod:`orchestrator.appctrl`), and turns a client tool call into a
``tool.invoke`` frame whose terminal ``tool.result`` it awaits and returns to the
agent loop.

The moving parts:

- A single reader task decodes inbound frames by ``type`` and drives per-invocation
  state: ``tool.confirm_request`` extends the wait past the tool timeout (a human is
  now in the loop), ``tool.confirm_decision`` stashes the approval so the resolved
  :class:`~orchestrator.model.types.ToolResult` carries it (the orchestrator's
  server-side consent check depends on it), ``tool.result`` resolves the pending
  future, and ``turn.cancel`` abandons every in-flight invocation for that turn.
- ``caps.report`` snapshots the phone's granted capabilities per peer. Until the
  first report lands a peer is treated as holding no client capabilities (never as
  all-granted), so a policy-enabled but ungranted tool falls to ``unavailable``
  rather than silently running (tools.md section 4.3, risk of the caps race). When
  an :class:`~orchestrator.audit.AuditLog` is attached, each report is also recorded
  as a :class:`~orchestrator.audit.PermissionGrant` so the granted-capability state
  is auditable over time (tools.md section 7.2).
- The timeout split follows tools.md section 3.8: the orchestrator owns a 30 s wait
  for a non-confirming tool, but once a ``tool.confirm_request`` arrives it extends
  to the phone-owned 120 s human budget so it does not time out a legitimately
  pending human. Exactly one terminal result is produced per invocation; a late or
  duplicate ``tool.result`` for a resolved or cancelled invocation is dropped.

The stream is bound to one verified peer whose NodeId the sidecar delivers once at
attach time (tools.md section 3.1); there is no per-frame authorization side
channel over the raw passthrough, so one control stream carries exactly one peer.

A few public seams here are working and covered by tests but have no production
caller yet: :meth:`SidecarControlChannel.granted_capabilities` is staged for the
compose-time capability gate (``resolve_exposure`` / ``ToolExposure`` in
:mod:`orchestrator.tools`), and :func:`turn_scope` with
:meth:`SidecarControlChannel.cancel_turn` are staged for the voice barge-in path.
Their per-symbol docstrings note the intended consumer.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from orchestrator import appctrl
from orchestrator.audit import AuditLog, PermissionGrant
from orchestrator.model.types import ConfirmDecision, ToolCall, ToolResult, ToolSpec
from orchestrator.tools import capability_available

_logger = logging.getLogger(__name__)

# Cap each rendered argument in a confirmation-card summary so a long value cannot
# bloat the card text or the narrated line.
_MAX_SUMMARY_ARG_LEN = 40

# The orchestrator has no turn_id of its own today, so the channel takes one from
# this contextvar when a caller (a future voice/barge-in path) sets a turn scope,
# and otherwise mints a fresh ULID per invocation. Threading it here keeps the
# ``ToolChannel`` Protocol and the agent loop untouched (tools.md 3.2 turn_id).
_current_turn_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "sotto_current_turn_id", default=None
)


@contextmanager
def turn_scope(turn_id: str) -> Iterator[None]:
    """Bind a ``turn_id`` for every tool invocation dispatched inside the block.

    Lets a caller group a turn's invocations under one id so a barge-in can cancel
    the whole turn (tools.md section 3.7). Outside any scope the channel mints a
    fresh id per invocation. No production path binds a scope yet; its consumer is
    the voice barge-in path, and today it is exercised only by tests.

    Arguments:
        turn_id: The agent turn id to bind for the duration of the block.
    """
    token = _current_turn_id.set(turn_id)
    try:
        yield
    finally:
        _current_turn_id.reset(token)


def current_turn_id() -> str | None:
    """Return the ``turn_id`` bound by the enclosing :func:`turn_scope`, if any."""
    return _current_turn_id.get()


class ControlStreamLike(Protocol):
    """The transport the channel needs: one peer-bound stream of appctrl frames.

    :class:`~orchestrator.sidecar.client.ControlStream` satisfies this in
    production; tests substitute an in-memory duplex so no sidecar or peer is
    required.
    """

    @property
    def peer_node_id(self) -> str:
        """The verified iroh peer NodeId bound to this stream."""
        ...

    async def send_frame(self, payload: bytes) -> None:
        """Write one length-prefixed appctrl frame to the peer."""
        ...

    async def recv_frame(self) -> bytes | None:
        """Read one appctrl frame, or None at a clean end of stream."""
        ...

    async def aclose(self) -> None:
        """Close the stream."""
        ...


# An async factory that attaches (or re-attaches) a control stream to a phone.
# Production passes ``SidecarClient.attach_control``; tests pass a fake.
type Attacher = Callable[[], Awaitable[ControlStreamLike]]

# An optional narration hook fired when the phone shows a confirmation card, so the
# voice layer can say "I need your OK to send that text" (tools.md 3.4). Given the
# invocation id and the prompt.
type ConfirmNarrator = Callable[[str, str], Awaitable[None]]


@dataclass(slots=True)
class _Caps:
    """A peer's most recent granted-capability snapshot (``caps.report``)."""

    granted: frozenset[str]
    shizuku: bool


@dataclass(slots=True)
class _Invocation:
    """The in-flight state for one dispatched tool call, keyed by invocation id."""

    turn_id: str
    requires_confirmation: bool
    future: asyncio.Future[ToolResult]
    confirm_received: bool = False
    decision: ConfirmDecision | None = None


class SidecarControlChannel:
    """A :class:`ToolChannel` that round-trips client tool calls to the phone.

    Arguments:
        attacher: An async factory returning a peer-bound control stream. Called
            lazily on the first invocation and again after a stream drops, so the
            channel can be constructed before any phone is connected.
        tool_timeout: Seconds to wait for a non-confirming tool's result before
            synthesizing a ``timeout`` (tools.md section 3.8).
        human_timeout: The extended budget after a ``tool.confirm_request`` arrives,
            covering the phone-owned human wait.
        attach_timeout: Seconds to wait to obtain a control stream on demand.
        narrator: Optional hook fired when the phone raises a confirmation card.
        audit: Optional append-only audit trail. When set, each inbound
            ``caps.report`` is recorded as a :class:`PermissionGrant` snapshot so
            the granted-capability state is auditable over time (tools.md sections
            4.3 and 7.2). None leaves the grant trail unwritten.
    """

    def __init__(
        self,
        attacher: Attacher,
        *,
        tool_timeout: float = 30.0,
        human_timeout: float = 120.0,
        attach_timeout: float = 5.0,
        narrator: ConfirmNarrator | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self._attacher = attacher
        self._tool_timeout = tool_timeout
        self._human_timeout = human_timeout
        self._attach_timeout = attach_timeout
        self._narrator = narrator
        self._audit = audit

        self._stream: ControlStreamLike | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._attach_lock = asyncio.Lock()
        self._pending: dict[str, _Invocation] = {}
        self._caps: dict[str, _Caps] = {}
        # Strong references to in-flight confirm-narrator tasks. Holding them keeps
        # the event loop from garbage-collecting a task mid-flight and surfaces any
        # exception it raises; each task removes itself on completion.
        self._narrator_tasks: set[asyncio.Task[None]] = set()
        self._closing = False

    def granted_capabilities(self, peer_node_id: str | None = None) -> tuple[set[str], bool]:
        """Return a peer's granted capabilities, or none until its first report.

        Feeds the two-tier callability split (tools.md section 2.1): a tool is
        callable only when its capability is available. A peer with no report yet is
        treated as holding no client capabilities, never as all-granted (the caps
        race, tools.md section 4.3).

        This is the dispatch-side accessor the compose-time capability gate
        (``resolve_exposure`` / ``ToolExposure`` in :mod:`orchestrator.tools`) will
        read once per-turn tool exposure is resolved from the phone's ``caps.report``;
        it has no live caller yet and today is exercised only by tests.

        Arguments:
            peer_node_id: The peer to look up, or None for the currently attached
                stream's peer.

        Returns:
            The granted capability keys and the Shizuku flag, both empty/false when
            no report has been received.
        """
        if peer_node_id is None:
            peer_node_id = self._stream.peer_node_id if self._stream is not None else None
        caps = self._caps.get(peer_node_id) if peer_node_id is not None else None
        if caps is None:
            return set(), False
        return set(caps.granted), caps.shizuku

    async def invoke(
        self, call: ToolCall, spec: ToolSpec, *, requires_confirmation: bool
    ) -> ToolResult:
        """Round-trip one client tool call to the phone and return its result.

        Attaches a control stream on demand, refuses a call whose capability the
        phone has not granted (defense in depth, tools.md Appendix B), sends
        ``tool.invoke``, and awaits the single terminal ``tool.result`` within the
        section 3.8 budget, extending it once a confirmation card is raised.

        Arguments:
            call: The decoded tool call the model emitted.
            spec: The resolved runtime spec (executor and risk tier).
            requires_confirmation: Whether the phone must gate the call on a
                recorded human approval before it runs.

        Returns:
            The terminal :class:`ToolResult`. ``unavailable`` when no phone is
            reachable or the capability is not granted, ``timeout`` when the budget
            elapses, otherwise whatever the phone reported.
        """
        if self._closing:
            return _unavailable("phone_unreachable", "the control channel is closed")

        try:
            stream = await self._ensure_attached()
        except Exception as exc:
            # Any failure to obtain a stream is a phone-unreachable outcome, not a
            # turn-failing exception: the loop feeds the model an unavailable tool
            # message and moves on (tool_dispatch.py contract). CancelledError is a
            # BaseException, so a real cancellation still propagates past this.
            _logger.warning("control-stream attach failed: %s", exc)
            return _unavailable("phone_unreachable", "no phone control stream is attached")

        peer = stream.peer_node_id
        caps = self._caps.get(peer)
        # When caps is None the peer has not reported yet, so the Mac cannot prove a
        # grant is missing and deliberately does not refuse here: the phone is
        # authoritative and rejects an ungranted call itself, so the Mac lets the
        # call round-trip rather than falsely refusing it. This is the dispatch-time
        # backstop, distinct from the compose-time gate (granted_capabilities), which
        # conservatively treats an unreported peer as holding nothing.
        if caps is not None and not capability_available(
            spec.name, granted=set(caps.granted), shizuku=caps.shizuku
        ):
            # The phone has reported its grants and this capability is not among
            # them, so refuse before the round-trip and let the loop drop the tool
            # to tier two for the rest of the turn (tools.md section 3.6).
            return _unavailable("permission_missing", f"{spec.name} capability is not granted")

        turn_id = current_turn_id() or appctrl.new_message_id()
        invocation_id = call.id
        future: asyncio.Future[ToolResult] = asyncio.get_running_loop().create_future()
        inv = _Invocation(
            turn_id=turn_id, requires_confirmation=requires_confirmation, future=future
        )
        self._pending[invocation_id] = inv

        frame = appctrl.encode_tool_invoke(
            turn_id=turn_id,
            invocation_id=invocation_id,
            tool=spec.name,
            arguments=call.arguments,
            risk=spec.risk,
            requires_confirmation=requires_confirmation,
            summary=_summary(spec, call),
        )
        try:
            try:
                await stream.send_frame(frame)
            except (OSError, ValueError) as exc:
                _logger.warning("sending tool.invoke failed: %s", exc)
                return _unavailable("phone_unreachable", "the control stream is not writable")
            return await self._await_result(invocation_id, inv)
        finally:
            self._pending.pop(invocation_id, None)

    async def _await_result(self, invocation_id: str, inv: _Invocation) -> ToolResult:
        """Await one invocation's terminal result within the section 3.8 budget."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._tool_timeout
        extended = False
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return await self._synthesize_timeout(invocation_id, inv)
            try:
                # Shield so the timeout cancels only this wait, never the underlying
                # future that the reader task resolves.
                return await asyncio.wait_for(asyncio.shield(inv.future), remaining)
            except TimeoutError:
                if inv.requires_confirmation and inv.confirm_received and not extended:
                    # A human is on the card now; extend to the phone-owned budget
                    # rather than timing out a legitimately pending confirmation.
                    extended = True
                    deadline = loop.time() + self._human_timeout
                    continue
                return await self._synthesize_timeout(invocation_id, inv)

    async def _synthesize_timeout(self, invocation_id: str, inv: _Invocation) -> ToolResult:
        """Build a ``timeout`` result and cancel the turn if nothing else pends."""
        others = any(
            other is not inv and other.turn_id == inv.turn_id for other in self._pending.values()
        )
        if not others:
            await self._send_turn_cancel(inv.turn_id, "timeout")
        return ToolResult(
            status="timeout",
            error={"code": "timeout", "message": "the phone did not respond in time"},
        )

    async def _ensure_attached(self) -> ControlStreamLike:
        """Return the attached stream, obtaining one on demand under a lock."""
        if self._stream is not None:
            return self._stream
        async with self._attach_lock:
            if self._stream is not None:
                return self._stream
            stream = await asyncio.wait_for(self._attacher(), self._attach_timeout)
            self._stream = stream
            self._reader_task = asyncio.create_task(self._reader_loop(stream))
            return stream

    async def _reader_loop(self, stream: ControlStreamLike) -> None:
        """Decode inbound frames and drive per-invocation state until the stream ends."""
        try:
            while True:
                payload = await stream.recv_frame()
                if payload is None:
                    break
                try:
                    message = appctrl.decode(payload)
                except ValueError:
                    # A garbled body cannot be routed; drop it rather than tearing
                    # the whole stream down over one bad frame.
                    continue
                self._handle_message(message, stream.peer_node_id)
        except (OSError, asyncio.IncompleteReadError, ValueError):
            # A transport fault or an oversized frame (past the 1 MiB ceiling) ends
            # the stream; the finally fails every in-flight invocation.
            pass
        finally:
            self._on_stream_lost(stream)

    def _handle_message(self, message: dict[str, Any], peer_node_id: str) -> None:
        """Route one decoded control message to its per-invocation handler."""
        if appctrl.message_version(message) != appctrl.CTRL_PROTOCOL_VERSION:
            # An unknown protocol version is refused: warn and, if the frame names a
            # turn, abandon it so a mismatched peer cannot leave work hanging
            # (tools.md Appendix B).
            _logger.warning("dropping control frame with unknown version %r", message.get("v"))
            turn_id = message.get("turn_id")
            if isinstance(turn_id, str):
                self._cancel_local_turn(turn_id)
            return

        message_type = message.get("type")
        if message_type == appctrl.CAPS_REPORT:
            granted = message.get("granted")
            granted_keys = (
                frozenset(g for g in granted if isinstance(g, str))
                if isinstance(granted, list)
                else frozenset()
            )
            shizuku = bool(message.get("shizuku"))
            self._caps[peer_node_id] = _Caps(granted=granted_keys, shizuku=shizuku)
            # Record the snapshot so the permission_grants trail is the sequence of
            # granted-capability states over time, not always empty (tools.md 7.2).
            # Every report appends a row; identical consecutive reports are not
            # deduplicated, matching the append-only "sequence of states" design. An
            # audit-write fault must never tear down the control stream, so it is
            # caught here rather than escaping into the reader loop: the caps cache is
            # already updated, so the turn's callability is unaffected.
            if self._audit is not None:
                try:
                    self._audit.record_grant(
                        PermissionGrant(
                            granted=sorted(granted_keys),
                            shizuku=shizuku,
                            peer_id=peer_node_id,
                        )
                    )
                except Exception:
                    _logger.warning("recording caps.report grant failed", exc_info=True)
            return

        invocation_id = message.get("invocation_id")
        if message_type == appctrl.TOOL_CONFIRM_REQUEST:
            inv = self._pending.get(invocation_id) if isinstance(invocation_id, str) else None
            if inv is not None:
                inv.confirm_received = True
                if self._narrator is not None:
                    prompt = message.get("prompt")
                    task = asyncio.create_task(
                        self._narrator(invocation_id, prompt if isinstance(prompt, str) else "")
                    )
                    self._narrator_tasks.add(task)
                    task.add_done_callback(self._narrator_tasks.discard)
            return

        if message_type == appctrl.TOOL_CONFIRM_DECISION:
            inv = self._pending.get(invocation_id) if isinstance(invocation_id, str) else None
            decision = message.get("decision")
            if inv is not None and decision in ("approved", "denied"):
                inv.decision = decision
            return

        if message_type == appctrl.TOOL_RESULT:
            self._resolve_result(message, invocation_id)
            return

        if message_type == appctrl.TURN_CANCEL:
            turn_id = message.get("turn_id")
            if isinstance(turn_id, str):
                self._cancel_local_turn(turn_id)
            return
        # An unknown future type is ignored so forward compatibility is preserved.

    def _resolve_result(self, message: dict[str, Any], invocation_id: object) -> None:
        """Resolve one invocation's future from a ``tool.result`` frame."""
        if not isinstance(invocation_id, str):
            return
        inv = self._pending.get(invocation_id)
        if inv is None or inv.future.done():
            # No pending entry (already resolved, cancelled, or a duplicate) means a
            # late result the contract drops: exactly one terminal result per id.
            return
        status = message.get("status")
        if status not in ("ok", "denied", "error", "unavailable", "timeout"):
            _logger.warning("tool.result carried unknown status %r", status)
            status = "error"
        output = message.get("output")
        error = message.get("error")
        inv.future.set_result(
            ToolResult(
                status=status,  # type: ignore[arg-type]
                output=output if isinstance(output, dict) else None,
                error=error if isinstance(error, dict) else None,
                decision=inv.decision,
            )
        )

    def _cancel_local_turn(self, turn_id: str) -> None:
        """Fail every pending invocation for a cancelled turn (tools.md 3.7)."""
        for invocation_id, inv in list(self._pending.items()):
            if inv.turn_id == turn_id and not inv.future.done():
                inv.future.set_result(
                    ToolResult(
                        status="error",
                        error={"code": "turn_cancelled", "message": "the turn was cancelled"},
                    )
                )
                # Drop it so a late tool.result for the cancelled invocation is
                # ignored rather than racing a second resolution.
                self._pending.pop(invocation_id, None)

    async def cancel_turn(self, turn_id: str, reason: str = "user_cancel") -> None:
        """Cancel a turn on both ends: notify the phone and fail local invocations.

        Staged for the voice barge-in path (a barge-in tears down the in-flight turn
        on both ends); it has no live caller today.

        Arguments:
            turn_id: The agent turn to abandon.
            reason: One of ``barge_in``, ``user_cancel``, ``timeout``, ``error``.
        """
        await self._send_turn_cancel(turn_id, reason)
        self._cancel_local_turn(turn_id)

    async def _send_turn_cancel(self, turn_id: str, reason: str) -> None:
        """Best-effort ``turn.cancel`` to the phone; a dead stream is ignored."""
        stream = self._stream
        if stream is None:
            return
        try:
            await stream.send_frame(appctrl.encode_turn_cancel(turn_id=turn_id, reason=reason))
        except (OSError, ValueError) as exc:
            _logger.warning("sending turn.cancel failed: %s", exc)

    def _on_stream_lost(self, stream: ControlStreamLike) -> None:
        """Detach a dropped stream and fail every invocation waiting on it."""
        if self._stream is stream:
            self._stream = None
            self._reader_task = None
        pending, self._pending = self._pending, {}
        for inv in pending.values():
            if not inv.future.done():
                inv.future.set_result(
                    _unavailable("phone_unreachable", "the control stream closed")
                )

    async def aclose(self) -> None:
        """Close the channel: stop the reader, drop the stream, fail pending work."""
        self._closing = True
        task = self._reader_task
        self._reader_task = None
        stream = self._stream
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if stream is not None:
            await stream.aclose()
        self._on_stream_lost(stream)  # type: ignore[arg-type]


def _unavailable(code: str, message: str) -> ToolResult:
    """Build a terminal ``unavailable`` result with a machine code."""
    return ToolResult(status="unavailable", error={"code": code, "message": message})


def _summary(spec: ToolSpec, call: ToolCall) -> str:
    """Build the plain-text confirmation-card summary for a ``tool.invoke``.

    A concise, markdown-free one-liner naming the tool and its arguments. The phone
    may render its own card copy; this is the fallback the card shows and the Mac
    narrates (tools.md sections 3.3, 3.4).
    """
    if not call.arguments:
        return spec.description
    args = ", ".join(f"{key}={_render_arg(value)}" for key, value in call.arguments.items())
    return f"{spec.description} ({args})"


def _render_arg(value: object, *, limit: int = _MAX_SUMMARY_ARG_LEN) -> str:
    """Render one argument value as a length-capped, single-line repr.

    Arguments:
        value: The argument value to render.
        limit: Maximum characters before the rendered text is truncated.

    Returns:
        The repr of the value, truncated with a trailing ``...`` when it exceeds
        the limit. repr escapes newlines, so the result stays single-line.
    """
    text = repr(value)
    if len(text) > limit:
        return text[:limit] + "..."
    return text
