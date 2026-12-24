# SPDX-License-Identifier: AGPL-3.0-only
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
  is auditable over time (tools.md section 7.2). An optional ``requestable`` list
  (permission not granted, but the phone asks at use) counts as available for gating
  and the dispatch backstop, and is never audited as granted.
- The timeout split follows tools.md section 3.8: the orchestrator owns a 30 s wait
  for a non-confirming tool, but once a ``tool.confirm_request`` arrives it extends
  to the phone-owned 120 s human budget so it does not time out a legitimately
  pending human. Exactly one terminal result is produced per invocation; a late or
  duplicate ``tool.result`` for a resolved or cancelled invocation is dropped.

Each stream is bound to one verified peer whose NodeId the sidecar delivers once at
attach time (tools.md section 3.1); there is no per-frame authorization side
channel over the raw passthrough, so one control stream carries exactly one peer,
and a frame only touches the invocations that were sent on its own stream.

The channel attaches eagerly. :meth:`SidecarControlChannel.start` (the lifespan
calls it) runs a background loop that always keeps one ``control.attach``
pending, so a phone's stream is taken, and its opening ``caps.report`` read and
audited, as soon as the phone connects rather than on the first tool call. The
loop retries a failed attach (the sidecar absent, restarting, or not answering)
with a capped backoff, the same shape as the sync acceptor's. The channel holds
the newest stream per peer: a phone that reconnects replaces its older stream,
which is closed, so a dead stream queued in the sidecar never shadows a live one.

A tool call goes to the phone that drove its turn. The agent loop passes the turn's
verified peer id; the channel uses that peer's stream only, waiting the attach
budget for it, and answers ``phone_unreachable`` when it has none. It never falls
back to another phone. A turn with no peer id (a Mac-originated chat) uses the
stream only when exactly one phone is attached; with several it is refused, since
nothing says which phone should act. The newest attach is never a target.

A tool call's ``turn_id`` is the one bound by :func:`turn_scope`. The completion
route binds it from the ``X-Sotto-Turn-Id`` header (api.md section 7.7), which the
phone sends on a voice turn so it can match a confirmation request to the turn it
spoke; with no header each invocation gets a fresh id.

Two public seams are working and covered by tests but have no production caller:
:meth:`SidecarControlChannel.granted_capabilities` (the compose-time gate reads
:meth:`SidecarControlChannel.caps_report` instead) and
:meth:`SidecarControlChannel.cancel_turn`, which is staged for the voice barge-in path.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from orchestrator import appctrl
from orchestrator.audit import AuditLog, PermissionGrant
from orchestrator.model.types import ConfirmDecision, ToolCall, ToolResult, ToolSpec
from orchestrator.sidecar import SidecarError
from orchestrator.store import PeerCaps
from orchestrator.tools import REQUESTABLE_CAPABILITIES, capability_available, gated_tools

_logger = logging.getLogger(__name__)

RETRY_INITIAL_S = 0.5
"""The first wait after an attach fails; it doubles on each failure."""

RETRY_MAX_S = 30.0
"""The longest wait between two attach attempts."""

CLOSE_TIMEOUT_S = 2.0
"""How long closing a dropped or replaced stream may take before it is abandoned."""

# Cap each rendered argument in a confirmation-card summary so a long value cannot
# bloat the card text or the narrated line.
_MAX_SUMMARY_ARG_LEN = 40

# The turn id a tool call carries. The completion route binds it from the phone's
# ``X-Sotto-Turn-Id`` header (api.md 7.7) for the whole turn, streamed or buffered;
# outside a scope the channel mints a fresh ULID per invocation. Threading it here
# keeps the ``ToolChannel`` Protocol and the agent loop untouched (tools.md 3.2).
_current_turn_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "sotto_current_turn_id", default=None
)


@contextmanager
def turn_scope(turn_id: str) -> Iterator[None]:
    """Bind a ``turn_id`` for every tool invocation dispatched inside the block.

    Groups a turn's invocations under one id, so the phone can match a
    confirmation request to the voice turn it sent and either side can cancel the
    whole turn (tools.md sections 3.2 and 3.7). Outside any scope the channel mints
    a fresh id per invocation. The completion route binds it from the
    ``X-Sotto-Turn-Id`` header; a streamed turn's body binds it through
    :func:`iterate_in_turn_scope`, since the body runs after the handler returns.

    Arguments:
        turn_id: The agent turn id to bind for the duration of the block.
    """
    token = _current_turn_id.set(turn_id)
    try:
        yield
    finally:
        _current_turn_id.reset(token)


async def iterate_in_turn_scope[T](body: AsyncIterator[T], turn_id: str) -> AsyncGenerator[T]:
    """Yield ``body``'s items, running each step of it inside :func:`turn_scope`.

    A streamed response iterates its body after the route handler has returned, so
    a scope the handler opened has already closed. The scope is bound around each
    step rather than across a ``yield``: a step always starts and ends in the task
    that awaits it, so the binding never leaks into the consumer, and a body closed
    from another task (a client disconnect) still resets cleanly.

    Arguments:
        body: The iterator to run in the scope.
        turn_id: The turn id every step binds.

    Yields:
        Each item of ``body``, unchanged.
    """
    try:
        while True:
            with turn_scope(turn_id):
                try:
                    item = await anext(body)
                except StopAsyncIteration:
                    return
            yield item
    finally:
        aclose = getattr(body, "aclose", None)
        if aclose is not None:
            with turn_scope(turn_id):
                await aclose()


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


# An async factory that waits for the next control stream a phone opens. The
# attach loop calls it again as soon as it returns. Production passes
# ``SidecarClient.attach_control``; tests pass a fake.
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
    # Capabilities whose OS permission is not granted but the phone asks for at the
    # point of use (tools.md 4.3). Callable for gating, never audited as granted.
    requestable: frozenset[str] = frozenset()

    @property
    def callable(self) -> set[str]:
        """The capabilities a gate treats as available: granted plus requestable."""
        return set(self.granted | self.requestable)


@dataclass(slots=True)
class _Invocation:
    """The in-flight state for one dispatched tool call, keyed by invocation id."""

    turn_id: str
    requires_confirmation: bool
    future: asyncio.Future[ToolResult]
    stream: ControlStreamLike
    confirm_received: bool = False
    decision: ConfirmDecision | None = None
    on_confirm_wait: Callable[[], None] | None = None


class SidecarControlChannel:
    """A :class:`ToolChannel` that round-trips client tool calls to the phone.

    Arguments:
        attacher: An async factory that waits for the next peer-bound control
            stream. Construction calls nothing; :meth:`start` runs the loop that
            keeps one call to it pending, so the channel can be built before any
            sidecar or phone is up.
        tool_timeout: Seconds to wait for a non-confirming tool's result before
            synthesizing a ``timeout`` (tools.md section 3.8).
        human_timeout: The extended budget after a ``tool.confirm_request`` arrives,
            covering the phone-owned human wait.
        attach_timeout: Seconds a tool call waits for a stream when none is
            attached, before it resolves to ``unavailable``.
        narrator: Optional hook fired when the phone raises a confirmation card.
        audit: Optional append-only audit trail. When set, each inbound
            ``caps.report`` is recorded as a :class:`PermissionGrant` snapshot so
            the granted-capability state is auditable over time (tools.md sections
            4.3 and 7.2). None leaves the grant trail unwritten.
        on_caps_report: Optional hook called, synchronously and without awaiting anything,
            with a peer's id and its :class:`~orchestrator.store.PeerCaps` when a report
            differs from the last one the channel held for that peer (restored ones count),
            so the owner can store it. A raised exception is logged and ignored.
        on_gated_change: Optional hook called, synchronously and without awaiting
            anything, when the set of tools the sole attached phone's ``caps.report``
            gates changes: a report that lifts or adds a gate, or any attach or drop
            that changes which phone is the sole one (one to two, two to one, one to
            none). Not called once the channel is closing. The prompt's tool block
            changes with it, so the owner re-anchors the prompt cache. With several
            phones attached the gated set is empty (policy-only).
        retry_initial: The first backoff after a failed attach, in seconds.
        retry_max: The backoff ceiling, in seconds.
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
        on_gated_change: Callable[[], None] | None = None,
        on_caps_report: Callable[[str, PeerCaps], None] | None = None,
        retry_initial: float = RETRY_INITIAL_S,
        retry_max: float = RETRY_MAX_S,
    ) -> None:
        self._on_gated_change = on_gated_change
        self._on_caps_report = on_caps_report
        self._attacher = attacher
        self._tool_timeout = tool_timeout
        self._human_timeout = human_timeout
        self._attach_timeout = attach_timeout
        self._narrator = narrator
        self._audit = audit
        self._retry_initial = retry_initial
        self._retry_max = retry_max

        # The newest stream per peer, in attach order. Each stream has one reader
        # task, which owns the stream's lifetime (it closes the stream when it
        # ends, however it ends).
        self._streams: dict[str, ControlStreamLike] = {}
        self._readers: dict[ControlStreamLike, asyncio.Task[None]] = {}
        # Futures of tool calls waiting for a stream to attach; each adoption wakes
        # them all so a call waiting for its own phone re-checks.
        self._attach_waiters: set[asyncio.Future[None]] = set()
        # Set while the attach loop's latest attempt could not reach the sidecar at
        # all, so a tool call fails at once instead of waiting for a phone that
        # cannot attach. Cleared as each attempt starts.
        self._sidecar_down = asyncio.Event()
        # Set by a tool call that failed fast on a down sidecar, to cut the attach
        # loop's backoff short: a sidecar that came back is then noticed by the
        # next call, not up to ``retry_max`` later.
        self._retry_now = asyncio.Event()
        self._attach_task: asyncio.Task[None] | None = None
        # Tasks closing a replaced stream, so the attach loop never waits on one.
        self._retiring: set[asyncio.Task[None]] = set()
        self._pending: dict[str, _Invocation] = {}
        self._caps: dict[str, _Caps] = {}
        # The last report each peer sent, kept past its stream's loss: it renders the
        # prompt's tool block (see prompt_caps_report), never gates a dispatch.
        self._last_caps: dict[str, _Caps] = {}
        # Strong references to in-flight confirm-narrator tasks. Holding them keeps
        # the event loop from garbage-collecting a task mid-flight and surfaces any
        # exception it raises; each task removes itself on completion.
        self._narrator_tasks: set[asyncio.Task[None]] = set()
        self._closing = False

    @property
    def running(self) -> bool:
        """Whether the attach loop is alive."""
        return self._attach_task is not None and not self._attach_task.done()

    @property
    def peers(self) -> tuple[str, ...]:
        """The peers with an attached stream, oldest attach first."""
        return tuple(self._streams)

    async def start(self) -> None:
        """Start the attach loop that keeps one ``control.attach`` pending; returns at once.

        Idempotent while running. After :meth:`aclose` it starts the channel again.
        """
        if self.running:
            return
        self._closing = False
        self._attach_task = asyncio.create_task(self._attach_loop(), name="tool-control-attach")
        self._attach_task.add_done_callback(_log_unexpected_exit)

    def granted_capabilities(self, peer_node_id: str | None = None) -> tuple[set[str], bool]:
        """Return a peer's granted capabilities, or none until its first report.

        Feeds the two-tier callability split (tools.md section 2.1): a tool is
        callable only when its capability is available. A peer with no report yet is
        treated as holding no client capabilities, never as all-granted (the caps
        race, tools.md section 4.3).

        The compose-time gate uses :meth:`caps_report` instead, which can tell "no
        report" from "reported nothing".

        Arguments:
            peer_node_id: The peer to look up, or None for the only attached phone.
                With none or several attached, None grants nothing (the same rule a
                tool call with no peer id follows).

        Returns:
            The granted capability keys and the Shizuku flag, both empty/false when
            no report has been received.
        """
        if peer_node_id is None:
            peer_node_id = self._only_peer()
        caps = self._caps.get(peer_node_id) if peer_node_id is not None else None
        if caps is None:
            return set(), False
        return caps.callable, caps.shizuku

    def caps_report(self, peer_node_id: str | None = None) -> tuple[set[str], bool] | None:
        """Return a peer's cached ``caps.report``, or None when it has sent none.

        The report lasts one connection: it is dropped when the peer's current stream
        is lost, and kept when a reconnect replaces the stream (the new stream reports
        again; until it does the old grants stand).

        The compose-time capability gate reads this (tools.md 2.1, 4.3). Unlike
        :meth:`granted_capabilities`, it tells "no report yet" (None, the gate stays
        out of the way and the dispatch-time backstop covers the call) from "reported
        nothing granted" (empty set, every phone tool needs a permission).

        Arguments:
            peer_node_id: The peer to look up, or None for the only attached phone.
                With none or several attached, None names no phone and has no report.

        Returns:
            The granted capability keys and the Shizuku flag, or None when no report
            exists for that peer.
        """
        if peer_node_id is None:
            peer_node_id = self._only_peer()
        caps = self._caps.get(peer_node_id) if peer_node_id is not None else None
        if caps is None:
            return None
        return caps.callable, caps.shizuku

    def restore_caps(self, reports: Mapping[str, PeerCaps]) -> None:
        """Seed the prompt's view with the reports a previous run stored.

        A restarted orchestrator has no report until the phone dials in with its first turn, so
        its anchor rendered every phone tool as callable and that turn departed from it at the
        permission section: a cold read of the whole prompt. A restored report feeds only
        :meth:`prompt_caps_report`. It never grants a call (:meth:`caps_report` and the dispatch
        backstop read the live report), never replaces a report this process already holds, and
        fires no hook (the owner anchors after restoring).

        Arguments:
            reports: Each peer's stored report.
        """
        for peer_node_id, report in reports.items():
            self._last_caps.setdefault(
                peer_node_id,
                _Caps(
                    granted=frozenset(report.granted),
                    shizuku=report.shizuku,
                    requestable=frozenset(
                        key for key in report.requestable if key in REQUESTABLE_CAPABILITIES
                    ),
                ),
            )

    def prompt_caps_report(self, peer_node_id: str | None = None) -> tuple[set[str], bool] | None:
        """Return the report that renders a prompt's tool block: the current one, else the last.

        A phone that flaps loses its current report with its stream
        (:meth:`caps_report`), and its next report follows the new stream by a moment.
        A turn that lands in that gap would render the policy-only tool block, a
        different prompt from the one the warm sent, so the model would read the whole
        prompt cold (tens of seconds). Until the new report arrives the last one
        stands: a phone's grants rarely change, and a call the new report revokes is
        still refused at dispatch, which reads only the current report.

        Arguments:
            peer_node_id: The peer to look up, or None for the only attached phone, else
                (with none attached) the only phone that has ever reported.

        Returns:
            The granted capability keys and the Shizuku flag, or None when the peer has
            never reported to this process (a report restored at startup counts).
        """
        if peer_node_id is None:
            peer_node_id = self._only_peer()
        if peer_node_id is None and not self._streams and len(self._last_caps) == 1:
            # No phone is attached (a restart, or the only phone dropped) and exactly one has
            # ever reported: the prompt keeps the block that phone's turns will render.
            peer_node_id = next(iter(self._last_caps))
        caps = self._caps.get(peer_node_id) if peer_node_id is not None else None
        if caps is None and peer_node_id is not None:
            caps = self._last_caps.get(peer_node_id)
        if caps is None:
            return None
        return caps.callable, caps.shizuku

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

        Targets the turn's own phone: ``peer_id``'s stream when given (waiting up to
        the attach budget for it, never falling back to another phone), else the
        only attached phone (refused when several are attached). Refuses a call whose
        capability the phone has not granted (defense in depth, tools.md Appendix B),
        sends ``tool.invoke``, and awaits the single terminal ``tool.result`` within
        the section 3.8 budget, extending it once a confirmation card is raised.

        Arguments:
            call: The decoded tool call the model emitted.
            spec: The resolved runtime spec (executor and risk tier).
            requires_confirmation: Whether the phone must gate the call on a
                recorded human approval before it runs.
            peer_id: The verified peer id of the phone that drove the turn, or None
                for a turn that named no phone.
            on_confirm_wait: Called at most once, synchronously and without blocking,
                when the phone raises the first confirmation card for this call, so
                the loop can show that the turn is waiting on a person. A channel that
                never asks for confirmation (and a server tool) never calls it.

        Returns:
            The terminal :class:`ToolResult`. ``unavailable`` when the target phone
            is not reachable or the capability is not granted, ``timeout`` when the budget
            elapses, otherwise whatever the phone reported.
        """
        if self._closing:
            return _unavailable("phone_unreachable", "the control channel is closed")

        # A blank id names no phone, exactly like None.
        if peer_id is not None and not peer_id.strip():
            peer_id = None
        stream = await self._target_stream(peer_id)
        if stream is None:
            # The target phone is not connected: a phone-unreachable outcome, not a
            # turn-failing exception. The loop feeds the model an unavailable tool
            # message and moves on (tool_dispatch.py contract).
            if peer_id is not None:
                return _unavailable("phone_unreachable", "the turn's phone is not connected")
            if len(self._streams) > 1:
                return _unavailable(
                    "phone_unreachable",
                    "the turn did not name a phone and several phones are connected",
                )
            return _unavailable("phone_unreachable", "no phone control stream is attached")

        peer = stream.peer_node_id
        caps = self._caps.get(peer)
        # When caps is None the peer has not reported yet, so the Mac cannot prove a
        # grant is missing and deliberately does not refuse here: the phone is
        # authoritative and rejects an ungranted call itself, so the Mac lets the
        # call round-trip rather than falsely refusing it. This is the dispatch-time
        # backstop, and the compose-time gate (caps_report) likewise leaves an
        # unreported peer's tools exposed.
        if caps is not None and not capability_available(
            spec.name, granted=caps.callable, shizuku=caps.shizuku
        ):
            # The phone has reported its grants and this capability is not among
            # them, so refuse before the round-trip and let the loop drop the tool
            # to tier two for the rest of the turn (tools.md section 3.6).
            return _unavailable("permission_missing", f"{spec.name} capability is not granted")

        turn_id = current_turn_id() or appctrl.new_message_id()
        invocation_id = call.id
        future: asyncio.Future[ToolResult] = asyncio.get_running_loop().create_future()
        inv = _Invocation(
            turn_id=turn_id,
            requires_confirmation=requires_confirmation,
            future=future,
            stream=stream,
            on_confirm_wait=on_confirm_wait,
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
            await self._send_turn_cancel(inv.turn_id, "timeout", inv.stream)
        return ToolResult(
            status="timeout",
            error={"code": "timeout", "message": "the phone did not respond in time"},
        )

    def _only_peer(self) -> str | None:
        """The attached peer when exactly one phone is attached, else None."""
        return next(iter(self._streams)) if len(self._streams) == 1 else None

    def _stream_for(self, peer_id: str | None) -> ControlStreamLike | None:
        """The stream a call targets right now, or None (never another phone's)."""
        if peer_id is None:
            only = self._only_peer()
            return self._streams[only] if only is not None else None
        return self._streams.get(peer_id)

    async def _target_stream(self, peer_id: str | None) -> ControlStreamLike | None:
        """Return the target phone's stream, waiting (bounded) for it to attach.

        With a ``peer_id`` only that peer's stream is a target, and the wait is for
        that peer. With none, the wait is for a first phone and the stream is used
        only if exactly one is attached. Only a running channel waits: a channel
        that was never started, or was closed, has no loop that could attach one.
        Nor does a channel whose latest attach could not reach the sidecar at all,
        since no phone can attach through it; the wait also ends early if an
        attempt fails that way meanwhile. A call that finds the sidecar down wakes
        the attach loop to retry now rather than after the rest of its backoff, and
        still fails at once.
        """
        wanted = (
            (lambda: peer_id in self._streams)
            if peer_id is not None
            else (lambda: bool(self._streams))
        )
        if not wanted() and self.running and self._sidecar_down.is_set():
            self._retry_now.set()
        elif not wanted() and self.running:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._attach_timeout
            while (
                not wanted()
                and not self._sidecar_down.is_set()
                and not self._closing
                and self.running
            ):
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                woken: asyncio.Future[None] = loop.create_future()
                self._attach_waiters.add(woken)
                down = asyncio.ensure_future(self._sidecar_down.wait())
                try:
                    await asyncio.wait(
                        [woken, down], timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    self._attach_waiters.discard(woken)
                    woken.cancel()
                    down.cancel()
        return self._stream_for(peer_id)

    async def _attach_loop(self) -> None:
        """Keep one attach pending, adopting every stream it yields."""
        delay = self._retry_initial
        failures = 0
        while True:
            self._sidecar_down.clear()
            self._retry_now.clear()
            try:
                stream = await self._attacher()
            except (SidecarError, OSError) as exc:
                # The sidecar is absent, restarting, or not answering: wait and try
                # again, loudly only the first time.
                if _sidecar_unreachable(exc):
                    self._sidecar_down.set()
                failures += 1
                log = _logger.warning if failures == 1 else _logger.debug
                log("tools: attaching the phone control stream failed (%r); retrying", exc)
                await self._backoff(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            except Exception:
                failures += 1
                _logger.exception("tools: attaching the phone control stream failed unexpectedly")
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._retry_max)
                continue
            if failures:
                _logger.info("tools: attached to the sidecar again")
            failures = 0
            delay = self._retry_initial
            await self._adopt(stream)

    async def _backoff(self, delay: float) -> None:
        """Sleep ``delay`` seconds before the next attach, or less if a call wakes it."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._retry_now.wait(), delay)

    async def _adopt(self, stream: ControlStreamLike) -> None:
        """Make ``stream`` its peer's stream and start reading it; close any older one."""
        peer = stream.peer_node_id
        before = self._sole_gated()
        older = self._streams.pop(peer, None)
        # Re-inserted, so the peer moves to the end of the attach order.
        self._streams[peer] = stream
        self._notify_if_sole_gated_changed(before)
        for waiter in self._attach_waiters:
            if not waiter.done():
                waiter.set_result(None)
        self._readers[stream] = asyncio.create_task(
            self._reader_loop(stream), name="tool-control-reader"
        )
        if older is None:
            _logger.info("tools: control stream attached for %s", peer)
            return
        _logger.info("tools: a newer control stream from %s replaced the older one", peer)
        task = asyncio.create_task(self._retire(older), name="tool-control-retire")
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def _retire(self, stream: ControlStreamLike) -> None:
        """Stop a replaced stream's reader, fail what waits on it, and close it."""
        reader = self._readers.get(stream)
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        # A reader cancelled before it first ran never reached its own cleanup, so
        # do it here as well (both steps are safe to repeat).
        self._on_stream_lost(stream)
        await _close_quietly(stream)
        self._readers.pop(stream, None)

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
                self._handle_message(message, stream)
        except (OSError, asyncio.IncompleteReadError, ValueError):
            # A transport fault or an oversized frame (past the 1 MiB ceiling) ends
            # the stream; the finally fails every in-flight invocation on it.
            pass
        except Exception:
            _logger.exception("tools: reading the control stream failed")
        finally:
            self._on_stream_lost(stream)
            await _close_quietly(stream)
            if self._readers.get(stream) is asyncio.current_task():
                del self._readers[stream]

    def _handle_message(self, message: dict[str, Any], stream: ControlStreamLike) -> None:
        """Route one decoded control message to its per-invocation handler.

        A frame only reaches the invocations sent on its own stream, so one peer
        can never resolve, approve, or cancel another peer's tool call.
        """
        peer_node_id = stream.peer_node_id
        if appctrl.message_version(message) != appctrl.CTRL_PROTOCOL_VERSION:
            # An unknown protocol version is refused: warn and, if the frame names a
            # turn, abandon it so a mismatched peer cannot leave work hanging
            # (tools.md Appendix B).
            _logger.warning("dropping control frame with unknown version %r", message.get("v"))
            turn_id = message.get("turn_id")
            if isinstance(turn_id, str):
                self._cancel_local_turn(turn_id, stream)
            return

        message_type = message.get("type")
        if message_type == appctrl.CAPS_REPORT:
            granted = message.get("granted")
            granted_keys = (
                frozenset(g for g in granted if isinstance(g, str))
                if isinstance(granted, list)
                else frozenset()
            )
            requestable = message.get("requestable")
            requestable_keys = (
                frozenset(r for r in requestable if r in REQUESTABLE_CAPABILITIES)
                if isinstance(requestable, list)
                else frozenset()
            )
            shizuku = bool(message.get("shizuku"))
            if self._streams.get(peer_node_id) is not stream:
                # A report on a stream already replaced or retired describes a dead
                # connection, so it must not repopulate a cache its loss cleared.
                return
            before = self._sole_gated()
            report = _Caps(granted=granted_keys, shizuku=shizuku, requestable=requestable_keys)
            changed = self._last_caps.get(peer_node_id) != report
            self._caps[peer_node_id] = self._last_caps[peer_node_id] = report
            self._notify_if_sole_gated_changed(before)
            if changed:
                self._save_caps(peer_node_id, report)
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
            inv = self._pending_on(stream, invocation_id)
            if inv is not None:
                first = not inv.confirm_received
                inv.confirm_received = True
                if first and inv.on_confirm_wait is not None:
                    # Must never break the reader loop, so swallow and log the type only.
                    try:
                        inv.on_confirm_wait()
                    except Exception as exc:
                        _logger.warning("the confirm-wait callback failed: %s", type(exc).__name__)
                if self._narrator is not None:
                    prompt = message.get("prompt")
                    task = asyncio.create_task(
                        self._narrator(invocation_id, prompt if isinstance(prompt, str) else "")
                    )
                    self._narrator_tasks.add(task)
                    task.add_done_callback(self._narrator_tasks.discard)
            return

        if message_type == appctrl.TOOL_CONFIRM_DECISION:
            inv = self._pending_on(stream, invocation_id)
            decision = message.get("decision")
            if inv is not None and decision in ("approved", "denied"):
                inv.decision = decision
            return

        if message_type == appctrl.TOOL_RESULT:
            self._resolve_result(message, self._pending_on(stream, invocation_id))
            return

        if message_type == appctrl.TURN_CANCEL:
            turn_id = message.get("turn_id")
            if isinstance(turn_id, str):
                self._cancel_local_turn(turn_id, stream)
            return
        # An unknown future type is ignored so forward compatibility is preserved.

    def _pending_on(self, stream: ControlStreamLike, invocation_id: object) -> _Invocation | None:
        """Return the pending invocation with this id that was sent on ``stream``."""
        if not isinstance(invocation_id, str):
            return None
        inv = self._pending.get(invocation_id)
        return inv if inv is not None and inv.stream is stream else None

    def _resolve_result(self, message: dict[str, Any], inv: _Invocation | None) -> None:
        """Resolve one invocation's future from a ``tool.result`` frame."""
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

    def _cancel_local_turn(self, turn_id: str, stream: ControlStreamLike | None = None) -> None:
        """Fail every pending invocation for a cancelled turn (tools.md 3.7).

        Arguments:
            turn_id: The turn to abandon.
            stream: Only fail the invocations sent on this stream (a phone's own
                ``turn.cancel``), or None for every stream (the Mac's own cancel).
        """
        for invocation_id, inv in list(self._pending.items()):
            if stream is not None and inv.stream is not stream:
                continue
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
        streams = {
            id(inv.stream): inv.stream for inv in self._pending.values() if inv.turn_id == turn_id
        }
        if not streams:
            # Nothing pending names the phone that holds the turn, so cancel only on
            # the one attached phone, never on a guess among several.
            only = self._only_peer()
            if only is not None:
                streams[id(self._streams[only])] = self._streams[only]
        for stream in streams.values():
            await self._send_turn_cancel(turn_id, reason, stream)
        self._cancel_local_turn(turn_id)

    async def _send_turn_cancel(self, turn_id: str, reason: str, stream: ControlStreamLike) -> None:
        """Best-effort ``turn.cancel`` to the phone; a dead stream is ignored."""
        try:
            await stream.send_frame(appctrl.encode_turn_cancel(turn_id=turn_id, reason=reason))
        except (OSError, ValueError) as exc:
            _logger.warning("sending turn.cancel failed: %s", exc)

    def _sole_gated(self) -> frozenset[str]:
        """The tools gated for the phone ``caps_report(None)`` names (none when no sole phone)."""
        return gated_tools(self.prompt_caps_report())

    def _notify_if_sole_gated_changed(self, before: frozenset[str]) -> None:
        """Fire the hook when the sole phone's gated set differs from ``before``.

        Covers every change of which phone is "the sole phone" (one phone to two,
        two to one, one to none) as well as a report that changes its grants, since
        each one changes the tool block an anchor renders.
        """
        if before != self._sole_gated():
            self._notify_gated_change()

    def _save_caps(self, peer_node_id: str, report: _Caps) -> None:
        """Hand a changed report to the owner's save hook; never raises."""
        if self._on_caps_report is None:
            return
        try:
            self._on_caps_report(
                peer_node_id,
                PeerCaps(
                    granted=sorted(report.granted),
                    requestable=sorted(report.requestable),
                    shizuku=report.shizuku,
                ),
            )
        except Exception as exc:
            _logger.warning("the caps-report save hook failed: %s", type(exc).__name__)

    def _notify_gated_change(self) -> None:
        """Tell the owner the sole phone's gated tool set changed; never raises."""
        if self._on_gated_change is None or self._closing:
            return
        try:
            self._on_gated_change()
        except Exception:
            _logger.warning("the gated-tools change hook failed", exc_info=True)

    def _on_stream_lost(self, stream: ControlStreamLike) -> None:
        """Detach a dropped stream and fail every invocation that was sent on it."""
        peer = stream.peer_node_id
        if self._streams.get(peer) is stream:
            before = self._sole_gated()
            del self._streams[peer]
            _logger.info("tools: the control stream for %s closed", peer)
            # A report describes one connection: a phone whose current stream is
            # gone may have changed its grants since, so it is policy-only again until
            # it reports on its next stream. A stream replaced by a reconnect is not
            # the current one here, so its peer's report is kept for the new stream.
            self._caps.pop(peer, None)
            self._notify_if_sole_gated_changed(before)
        for invocation_id, inv in list(self._pending.items()):
            if inv.stream is not stream:
                continue
            self._pending.pop(invocation_id, None)
            if not inv.future.done():
                inv.future.set_result(
                    _unavailable("phone_unreachable", "the control stream closed")
                )

    async def aclose(self) -> None:
        """Close the channel: stop attaching, close every stream, fail pending work.

        Cancelling the pending attach closes its socket, so the sidecar never hands
        the next phone stream to a consumer that has left.
        """
        self._closing = True
        task, self._attach_task = self._attach_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        streams = list(self._readers)
        readers = [r for r in self._readers.values() if r is not asyncio.current_task()]
        for reader in readers:
            reader.cancel()
        # Each reader closes its stream and fails the invocations sent on it.
        await asyncio.gather(*readers, *self._retiring, return_exceptions=True)
        for stream in streams:
            # A reader cancelled before it first ran did neither, so repeat both.
            self._on_stream_lost(stream)
            await _close_quietly(stream)
        self._streams.clear()
        self._readers.clear()
        # Wake every call waiting for a phone so it returns now, not after its budget.
        for waiter in self._attach_waiters:
            if not waiter.done():
                waiter.set_result(None)
        pending, self._pending = self._pending, {}
        for inv in pending.values():
            if not inv.future.done():
                inv.future.set_result(
                    _unavailable("phone_unreachable", "the control channel is closed")
                )


async def _close_quietly(stream: ControlStreamLike) -> None:
    """Close a stream, bounded, logging rather than raising a transport fault."""
    try:
        await asyncio.wait_for(stream.aclose(), CLOSE_TIMEOUT_S)
    except (OSError, TimeoutError) as exc:
        _logger.debug("tools: closing a control stream failed: %r", exc)


def _sidecar_unreachable(exc: BaseException) -> bool:
    """Whether an attach failed to reach the sidecar at all.

    True for a refused connection (nothing listens on the socket) or a missing
    socket file, raised bare or as the cause of the client's
    :class:`~orchestrator.sidecar.SidecarUnavailableError`. A sidecar that
    answered and then failed (a timeout, an error reply) is not unreachable.
    """
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ConnectionRefusedError | FileNotFoundError):
            return True
        seen = seen.__cause__
    return False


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


def _log_unexpected_exit(task: asyncio.Task[None]) -> None:
    """Log an attach loop that ended any way but a cancel: tool calls are down."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        _logger.error(
            "tools: the control attach loop stopped; phone tools are down until a restart",
            exc_info=exc,
        )
