# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""An async client for the iroh sidecar's local control socket.

The orchestrator owns none of the transport itself: iroh lives in the Rust
sidecar (docs/specs/transport.md section 2). This client is how the orchestrator
talks to that daemon over its local Unix domain socket. It speaks the NDJSON
control protocol, correlating responses to requests by ``id``, dispatching
unsolicited events to subscribers, and reconnecting transparently when the
sidecar restarts. A separate connection carries a raw data tunnel after
``tunnel.open`` upgrades it to byte passthrough (transport spec 2.2).

The socket is the trust boundary: anything that can open it is already local and
authorized, so there is no bearer token here (transport spec 2.2).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import TracebackType
from typing import Any

from orchestrator import sync
from orchestrator.appctrl import read_frame, write_frame
from orchestrator.sidecar.errors import (
    SidecarAlpnMismatchError,
    SidecarProtocolError,
    SidecarRPCError,
    SidecarTimeoutError,
    SidecarUnavailableError,
)
from orchestrator.sidecar.models import (
    ControlAttachInfo,
    HelloResult,
    NodeInfo,
    RevokeResult,
    SidecarEvent,
    Status,
    TrustPeer,
    TunnelInfo,
)

# A connection opener returns a connected asyncio stream pair. Injectable so
# tests (and the Android in-process loopback TCP case) can supply their own
# transport instead of a Unix domain socket.
Opener = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]

_CLIENT_NAME = "orchestrator"
_logger = logging.getLogger(__name__)

_CLIENT_VERSION = "0.1.0"
_MAX_LINE = 1 << 20  # 1 MiB control frame ceiling (transport spec section 10).

CTRL_ALPN = "sotto/ctrl/1"
"""The tool-control plane, which ``control.attach`` serves by default."""


class _RequestNotSent(SidecarUnavailableError):
    """Internal marker: the request bytes never reached the sidecar.

    A failure raised before or during the write is safe to retry, because the
    sidecar cannot have executed a request it never received. A connection that
    drops *after* a successful write is not this error: the request may already
    have run, so re-sending it could double-execute a mutation.
    """


class SidecarClient:
    """A control-channel client for one sidecar, with automatic reconnect.

    The client keeps a single control connection alive. It sends ``hello`` on
    every (re)connect to negotiate the protocol version and learn the sidecar's
    identity, then serves typed convenience methods and a generic
    :meth:`request` escape hatch on top. Data tunnels use their own short-lived
    connections opened by :meth:`open_tunnel`.

    Arguments:
        socket_path: Filesystem path to the sidecar's Unix domain socket.
        client: The client name reported in ``hello``.
        client_version: The client version reported in ``hello``.
        protocol_min: Lowest protocol version this client accepts.
        protocol_max: Highest protocol version this client accepts.
        connect_timeout: Total budget, in seconds, for establishing a connection.
            While the sidecar is starting the client retries within this budget.
        request_timeout: Default per-request response deadline, in seconds.
        reconnect: When True, a request that hits a dropped connection reconnects
            and retries once; when False, the drop surfaces immediately.
        opener: Optional connection opener overriding the default Unix-socket
            connect. Used by tests and alternative transports.
    """

    def __init__(
        self,
        socket_path: str | Path,
        *,
        client: str = _CLIENT_NAME,
        client_version: str = _CLIENT_VERSION,
        protocol_min: int = 1,
        protocol_max: int = 1,
        connect_timeout: float = 10.0,
        request_timeout: float = 30.0,
        reconnect: bool = True,
        opener: Opener | None = None,
    ) -> None:
        self._socket_path = Path(socket_path)
        self._client = client
        self._client_version = client_version
        self._protocol_min = protocol_min
        self._protocol_max = protocol_max
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._reconnect = reconnect
        self._opener = opener or self._default_opener
        # Set after the one error log for a tool-control attach that echoed the
        # wrong ALPN, so a reconnect loop does not repeat it.
        self._ctrl_alpn_logged = False

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._connected = False
        self._closing = False
        # Bumped on every successful connect so a retry can tell whether the
        # connection it failed on has already been replaced by another task.
        self._generation = 0
        self._next_id = 0
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._subscribers: set[_EventSubscription] = set()
        self._hello: HelloResult | None = None

    @property
    def hello(self) -> HelloResult | None:
        """The negotiated handshake result from the current connection, if any."""
        return self._hello

    @property
    def connected(self) -> bool:
        """Whether a control connection is currently established."""
        return self._connected

    async def _default_opener(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        return await asyncio.open_unix_connection(str(self._socket_path), limit=_MAX_LINE)

    async def connect(self) -> HelloResult:
        """Establish the control connection and complete the ``hello`` handshake.

        Retries within ``connect_timeout`` while the sidecar is still coming up.

        Returns:
            The negotiated :class:`HelloResult`.

        Raises:
            SidecarUnavailableError: The socket could not be opened in time.
            SidecarProtocolError: The handshake was malformed or out of range.
        """
        await self._ensure_connected()
        assert self._hello is not None
        return self._hello

    async def node_info(self) -> NodeInfo:
        """Return this node's identity and reachable address (``node.info``)."""
        return NodeInfo.model_validate(await self.request("node.info"))

    async def status(self) -> Status:
        """Return endpoint health: bound, trusted-peer count, active tunnels."""
        return Status.model_validate(await self.request("status"))

    async def trust_list(self) -> list[TrustPeer]:
        """Return the trusted peers the sidecar knows (``trust.list``)."""
        result = await self.request("trust.list")
        peers = result.get("peers") or []
        return [TrustPeer.model_validate(peer) for peer in peers]

    async def trust_revoke(self, node_id: str) -> RevokeResult:
        """Revoke a peer by NodeId and tear down its live connections.

        Arguments:
            node_id: The peer NodeId to revoke, lowercase hex.

        Returns:
            The :class:`RevokeResult` reporting how many connections were dropped.

        Raises:
            SidecarRPCError: The peer is unknown (``not_paired``) or the request
                was malformed (``bad_params``).
        """
        result = await self.request("trust.revoke", {"node_id": node_id})
        return RevokeResult.model_validate(result)

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one control request and return its ``result`` payload.

        If the connection is stale and the request never left the client, it
        reconnects and re-sends once (unless reconnect is disabled). A request
        that was already written before the connection dropped is *not* re-sent:
        the sidecar may have executed it, so retrying could double-execute a
        mutation (at-most-once for anything already on the wire).

        Arguments:
            method: The control method name (for example ``status``).
            params: The method params, or None for an empty object.
            timeout: Per-request response deadline; defaults to the client's.

        Returns:
            The ``result`` object from the ``ok`` response.

        Raises:
            SidecarRPCError: The sidecar returned ``ok:false``.
            SidecarUnavailableError: The connection could not be (re)established,
                or dropped after the request was sent.
            SidecarTimeoutError: No response arrived within the deadline.
        """
        await self._ensure_connected()
        generation = self._generation
        try:
            return await self._send(method, params, timeout)
        except _RequestNotSent as exc:
            if not self._reconnect:
                raise SidecarUnavailableError(str(exc)) from exc
            await self._reconnect_stale(generation)
            return await self._send(method, params, timeout)

    async def _send(
        self, method: str, params: dict[str, Any] | None, timeout: float | None
    ) -> dict[str, Any]:
        writer = self._writer
        if writer is None:
            raise _RequestNotSent("sidecar connection is not open")
        request_id = str(self._next_id)
        self._next_id += 1
        frame = json.dumps({"id": request_id, "method": method, "params": params or {}})
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            writer.write((frame + "\n").encode())
            await writer.drain()
        except OSError as exc:
            self._pending.pop(request_id, None)
            raise _RequestNotSent(f"writing to sidecar failed: {exc}") from exc

        try:
            message = await asyncio.wait_for(future, timeout or self._request_timeout)
        except TimeoutError as exc:
            raise SidecarTimeoutError(f"{method} timed out") from exc
        finally:
            # Always drop the correlation entry, including on a cancelled await, so
            # a barge-in cannot leak a pending future that only a later response or
            # a connection loss would otherwise reclaim. The success path already
            # popped it in ``_dispatch``; a second pop is a harmless no-op.
            self._pending.pop(request_id, None)

        if message.get("ok"):
            result = message.get("result")
            return result if isinstance(result, dict) else {}
        error = message.get("error") or {}
        raise SidecarRPCError(
            code=str(error.get("code", "internal")),
            message=str(error.get("message", "")),
        )

    async def _ensure_connected(self) -> None:
        if self._closing:
            raise SidecarUnavailableError("sidecar client is closed")
        if self._connected:
            return
        async with self._connect_lock:
            if self._connected:
                return
            await self._open_with_retries()

    async def _reconnect_stale(self, generation: int) -> None:
        """Replace a dropped connection, unless another task already did.

        Arguments:
            generation: The connection generation the caller's request failed on.
                If it still matches, this connection is the stale one and is torn
                down and replaced; if it has moved on, another task already
                reconnected and this call only ensures a connection exists.
        """
        if self._closing:
            raise SidecarUnavailableError("sidecar client is closed")
        async with self._connect_lock:
            if self._generation == generation:
                await self._teardown()
            if not self._connected:
                await self._open_with_retries()

    async def _open_with_retries(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._connect_timeout
        backoff = 0.05
        last_error: OSError | None = None
        while True:
            try:
                reader, writer = await self._opener()
                break
            except (OSError, TimeoutError) as exc:
                last_error = exc if isinstance(exc, OSError) else last_error
                if loop.time() >= deadline:
                    raise SidecarUnavailableError(
                        f"could not connect to sidecar at {self._socket_path}"
                    ) from exc
                await asyncio.sleep(min(backoff, max(0.0, deadline - loop.time())))
                backoff = min(backoff * 2, 0.5)

        self._reader = reader
        self._writer = writer
        self._reader_task = asyncio.create_task(self._reader_loop(reader))
        self._connected = True
        self._generation += 1
        try:
            self._hello = await self._handshake()
        except BaseException:
            await self._teardown()
            raise

    async def _handshake(self) -> HelloResult:
        result = await self._send(
            "hello",
            {
                "client": self._client,
                "client_version": self._client_version,
                "protocol_min": self._protocol_min,
                "protocol_max": self._protocol_max,
            },
            self._connect_timeout,
        )
        try:
            hello = HelloResult.model_validate(result)
        except ValueError as exc:
            raise SidecarProtocolError(f"malformed hello result: {exc}") from exc
        if not self._protocol_min <= hello.protocol_version <= self._protocol_max:
            raise SidecarProtocolError(
                f"sidecar negotiated protocol {hello.protocol_version}, "
                f"outside client range [{self._protocol_min}, {self._protocol_max}]"
            )
        return hello

    async def _reader_loop(self, reader: asyncio.StreamReader) -> None:
        """Read NDJSON lines, correlating responses and dispatching events."""
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    # A garbled line cannot be correlated; drop it rather than
                    # tearing the whole connection down over one bad frame.
                    continue
                if not isinstance(message, dict):
                    # The protocol is one JSON object per line; a bare array or
                    # scalar is not a frame we can route. Skip it defensively.
                    continue
                self._dispatch(message)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            # A transport fault or an overlong line (past the 1 MiB frame ceiling)
            # ends this connection; the finally fails every in-flight request so a
            # caller retries rather than hanging.
            pass
        finally:
            self._on_connection_lost()

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "ok" in message:
            request_id = message.get("id")
            future = self._pending.pop(str(request_id), None)
            if future is not None and not future.done():
                future.set_result(message)
            return
        if "event" in message:
            event = SidecarEvent(name=str(message["event"]), data=message.get("data") or {})
            for subscriber in list(self._subscribers):
                subscriber.push(event)

    def _on_connection_lost(self) -> None:
        """Mark the connection down and fail every in-flight request."""
        self._connected = False
        self._reader = None
        self._writer = None
        self._hello = None
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(SidecarUnavailableError("sidecar connection lost"))

    async def _teardown(self) -> None:
        """Cancel the reader task and close the writer, resetting to disconnected."""
        task = self._reader_task
        self._reader_task = None
        writer = self._writer
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, asyncio.TimeoutError):
                await writer.wait_closed()
        self._on_connection_lost()

    def subscribe(self) -> _EventSubscription:
        """Return a subscription that yields :class:`SidecarEvent` values.

        The subscription survives reconnects and can be used as an async context
        manager or iterated directly. Close it to stop receiving events.

        Returns:
            A new :class:`_EventSubscription`.
        """
        subscription = _EventSubscription(self)
        self._subscribers.add(subscription)
        return subscription

    def _unsubscribe(self, subscription: _EventSubscription) -> None:
        self._subscribers.discard(subscription)

    def open_tunnel(self, node_id: str, node_addr: dict[str, Any] | None = None) -> _TunnelContext:
        """Open a data tunnel to a trusted peer over a fresh connection.

        ``tunnel.open`` upgrades its connection to raw byte passthrough, so a
        tunnel cannot share the control connection. This opens a new connection,
        issues ``tunnel.open``, and on success hands back a :class:`DataTunnel`
        for the raw stream. Only a dialer sidecar accepts ``tunnel.open``; a
        listener rejects it with ``unknown_method`` (transport spec 2.6).

        Arguments:
            node_id: The trusted peer's NodeId to dial, lowercase hex.
            node_addr: Optional reachability hints (a NodeAddr mapping).

        Returns:
            An async context manager yielding a connected :class:`DataTunnel`.
        """
        return _TunnelContext(self, node_id, node_addr)

    async def _do_open_tunnel(self, node_id: str, node_addr: dict[str, Any] | None) -> DataTunnel:
        try:
            reader, writer = await self._opener()
        except OSError as exc:
            raise SidecarUnavailableError(
                f"could not connect to sidecar at {self._socket_path}"
            ) from exc
        # The writer is now open. Any non-success exit closes it, so a cancellation
        # (a barge-in) or a malformed ``tunnel.open`` result cannot leak the socket
        # or a half-open tunnel: ``_TunnelContext.__aexit__`` never runs here
        # because ``__aenter__`` has not returned.
        try:
            params: dict[str, Any] = {"node_id": node_id}
            if node_addr is not None:
                params["node_addr"] = node_addr
            frame = json.dumps({"id": "0", "method": "tunnel.open", "params": params})
            try:
                writer.write((frame + "\n").encode())
                await writer.drain()
                raw = await asyncio.wait_for(reader.readline(), self._connect_timeout)
            except (OSError, TimeoutError, asyncio.LimitOverrunError) as exc:
                raise SidecarUnavailableError("opening tunnel failed") from exc
            if not raw:
                raise SidecarUnavailableError("sidecar closed the tunnel before responding")
            try:
                message = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise SidecarProtocolError("malformed tunnel.open response") from exc
            if not message.get("ok"):
                error = message.get("error") or {}
                raise SidecarRPCError(
                    code=str(error.get("code", "internal")),
                    message=str(error.get("message", "")),
                )
            info = TunnelInfo.model_validate(message.get("result") or {})
        except BaseException:
            writer.close()
            raise
        return DataTunnel(reader, writer, info)

    async def attach_control(self, *, timeout: float | None = None) -> ControlStream:
        """Attach to the next inbound tool-control stream from a phone.

        ``control.attach`` pulls the next accepted control stream the listener
        sidecar has surfaced and, like ``tunnel.open``, upgrades this connection to
        raw byte passthrough, so it cannot share the control connection. This opens
        a fresh connection, issues ``control.attach``, and on success hands back a
        :class:`ControlStream` bound to the verified peer whose NodeId the sidecar
        returns out of band (tools.md section 3.1). Only a listener sidecar accepts
        ``control.attach``; a dialer rejects it with ``unknown_method``. The
        sidecar answers only once a phone has opened a stream, so the control
        channel's attach loop passes no ``timeout`` and keeps the call pending.
        It sends ``alpn: sotto/ctrl/1`` and checks the echo, but only to log: a
        sidecar that predates the echo (or hands over another plane) still gets
        its stream served, and one error log per client names the cause and the
        fix. Nothing is refused, unlike :meth:`attach_stream`.

        Arguments:
            timeout: Seconds to wait for the sidecar's answer, or None to wait for
                as long as it takes a stream to arrive.

        Returns:
            A connected :class:`ControlStream` carrying the peer identity and the
            length-prefixed appctrl frames.

        Raises:
            SidecarUnavailableError: The connection could not be established, the
                sidecar closed it before responding, or ``timeout`` elapsed.
            SidecarRPCError: The sidecar returned ``ok:false`` (for example
                ``unknown_method`` on a dialer).
            SidecarProtocolError: The ``control.attach`` result was malformed.
        """
        reader, writer, info = await self._attach(CTRL_ALPN, timeout, enforce=False)
        if info.alpn != CTRL_ALPN and not self._ctrl_alpn_logged:
            self._ctrl_alpn_logged = True
            shown = "no alpn" if info.alpn is None else repr(info.alpn)
            _logger.error(
                "tool control: asked the sidecar for alpn %r on control.attach, "
                "it answered with %s. The sidecar is out of date: rebuild and restart the "
                "sidecar before the orchestrator. Tool control keeps serving the stream "
                "it was handed.",
                CTRL_ALPN,
                shown,
            )
        return ControlStream(reader, writer, info)

    async def attach_stream(self, alpn: str, *, timeout: float | None = None) -> SyncStream:
        """Attach to the next inbound stream on one plane, framed for sync.

        Issues ``control.attach`` with an explicit ``alpn`` (transport.md 2.6), so
        the sidecar hands over the next admitted ``sotto/sync/1`` stream rather than
        a tool-control one. The sidecar answers only when a phone has opened such a
        stream, so a caller that wants to wait for one passes no ``timeout``. The
        write side stays open while waiting, because a half-close reads as hanging
        up and abandons the attach. Only a listener sidecar accepts it.

        Arguments:
            alpn: The plane to attach, for example ``sotto/sync/1``.
            timeout: Seconds to wait for the sidecar's answer, or None to wait for
                as long as it takes a stream to arrive.

        Returns:
            A :class:`SyncStream` bound to the verified peer, carrying the
            length-prefixed sync frames.

        Raises:
            SidecarUnavailableError: The connection could not be established, the
                sidecar closed it before responding, or ``timeout`` elapsed.
            SidecarRPCError: The sidecar returned ``ok:false`` (for example
                ``unknown_method`` on a dialer, or ``bad_params`` for an unknown
                ALPN).
            SidecarProtocolError: The ``control.attach`` result was malformed.
            SidecarAlpnMismatchError: The sidecar handed over a stream on another
                plane, or echoed no ALPN (a sidecar that predates the sync ALPN).
                That stream is closed, not returned.
        """
        reader, writer, info = await self._attach(alpn, timeout)
        return SyncStream(reader, writer, info)

    async def own_device_id(self) -> str:
        """Return this Mac's own endpoint id, the ``device_id`` it signs changes with.

        This is the ``node_id`` from the sidecar ``hello`` handshake, lowercase hex.
        It connects first when no connection is established yet.
        """
        hello = self._hello if self._hello is not None else await self.connect()
        return hello.node_id

    async def _attach(
        self, alpn: str, timeout: float | None, *, enforce: bool = True
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, ControlAttachInfo]:
        """Open a fresh connection, issue ``control.attach``, and return it upgraded.

        Arguments:
            alpn: The plane to attach.
            timeout: Seconds to wait for the answer, or None to wait without bound.
            enforce: Refuse a stream whose echoed ALPN differs. The tool-control
                attach passes False and only logs the difference.

        Returns:
            The upgraded reader and writer plus the attach result.

        Raises:
            SidecarAlpnMismatchError: ``enforce`` is set and the sidecar echoed a
                different ALPN, or none. The stream it handed over is closed.
        """
        try:
            reader, writer = await self._opener()
        except OSError as exc:
            raise SidecarUnavailableError(
                f"could not connect to sidecar at {self._socket_path}"
            ) from exc
        # The writer is now open. Any non-success exit closes it, so a cancellation
        # or a malformed result cannot leak the socket or a half-open stream.
        try:
            params = {"alpn": alpn}
            frame = json.dumps({"id": "0", "method": "control.attach", "params": params})
            try:
                writer.write((frame + "\n").encode())
                await writer.drain()
                raw = await asyncio.wait_for(reader.readline(), timeout)
            except (OSError, TimeoutError, asyncio.LimitOverrunError) as exc:
                raise SidecarUnavailableError("attaching control stream failed") from exc
            if not raw:
                raise SidecarUnavailableError("sidecar closed the stream before responding")
            try:
                message = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise SidecarProtocolError("malformed control.attach response") from exc
            if not message.get("ok"):
                error = message.get("error") or {}
                raise SidecarRPCError(
                    code=str(error.get("code", "internal")),
                    message=str(error.get("message", "")),
                )
            info = ControlAttachInfo.model_validate(message.get("result") or {})
            if enforce and info.alpn != alpn:
                # A sidecar that predates the sync ALPN ignores the request and
                # hands over the next tool-control stream; closing it here (below)
                # keeps it from being served as the wrong plane.
                raise SidecarAlpnMismatchError(requested=alpn, received=info.alpn)
        except BaseException:
            writer.close()
            raise
        return reader, writer, info

    async def aclose(self) -> None:
        """Close the control connection and all subscriptions."""
        self._closing = True
        for subscriber in list(self._subscribers):
            subscriber.close()
        self._subscribers.clear()
        await self._teardown()

    async def __aenter__(self) -> SidecarClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


class _EventSubscription:
    """An async iterator over sidecar events for one subscriber.

    Arguments:
        client: The owning client, used to unsubscribe on close.
    """

    def __init__(self, client: SidecarClient) -> None:
        self._client = client
        self._queue: asyncio.Queue[SidecarEvent | None] = asyncio.Queue()
        self._closed = False

    def push(self, event: SidecarEvent) -> None:
        """Enqueue an event for delivery (called by the client's reader loop)."""
        if not self._closed:
            self._queue.put_nowait(event)

    def close(self) -> None:
        """Stop the subscription and wake any pending iterator."""
        if self._closed:
            return
        self._closed = True
        self._client._unsubscribe(self)
        self._queue.put_nowait(None)

    def __aiter__(self) -> _EventSubscription:
        return self

    async def __anext__(self) -> SidecarEvent:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def aclose(self) -> None:
        """Close the subscription (async form for symmetry with iterators)."""
        self.close()

    async def __aenter__(self) -> _EventSubscription:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class DataTunnel:
    """A raw byte tunnel to a peer after ``tunnel.open`` upgraded the connection.

    The sidecar imposes no framing; the carried protocol (HTTP/1.1 with SSE)
    frames itself (transport spec 2.2). Bytes written here reach the peer's iroh
    stream and bytes from the peer are read back verbatim.

    Arguments:
        reader: The upgraded stream reader.
        writer: The upgraded stream writer.
        info: The direct/relay disposition from the ``tunnel.open`` result.
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, info: TunnelInfo
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._info = info

    @property
    def direct(self) -> bool:
        """True when the path is hole-punched direct, False when relayed."""
        return self._info.direct

    @property
    def relay_url(self) -> str | None:
        """The relay URL in use, if the path rides the relay."""
        return self._info.relay_url

    async def send(self, data: bytes) -> None:
        """Write bytes to the tunnel and flush them.

        Arguments:
            data: The bytes to send to the peer.
        """
        self._writer.write(data)
        await self._writer.drain()

    async def receive(self, size: int = 65536) -> bytes:
        """Read up to ``size`` bytes from the tunnel.

        Arguments:
            size: The maximum number of bytes to read.

        Returns:
            The bytes read, or empty bytes at end of stream.
        """
        return await self._reader.read(size)

    async def readline(self) -> bytes:
        """Read one newline-terminated line from the tunnel."""
        return await self._reader.readline()

    def stream(self, size: int = 65536) -> AsyncIterator[bytes]:
        """Yield chunks from the tunnel until it closes.

        Arguments:
            size: The maximum chunk size per read.

        Returns:
            An async iterator over the tunnel's byte chunks.
        """

        async def _iter() -> AsyncIterator[bytes]:
            while True:
                chunk = await self._reader.read(size)
                if not chunk:
                    return
                yield chunk

        return _iter()

    async def aclose(self) -> None:
        """Close the tunnel connection."""
        self._writer.close()
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await self._writer.wait_closed()

    async def __aenter__(self) -> DataTunnel:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


class ControlStream:
    """A raw tool-control stream to one phone after ``control.attach`` upgraded it.

    Carries the length-prefixed appctrl frames (tools.md section 3.1) verbatim in
    both directions and remembers the verified peer identity the sidecar delivered
    once at attach time, which binds the whole stream to that one peer (there is no
    per-frame authorization side channel over the passthrough). Framing itself
    lives in :mod:`orchestrator.appctrl`; this is only the transport.

    Arguments:
        reader: The upgraded stream reader.
        writer: The upgraded stream writer.
        info: The peer identity and direct/relay disposition from the attach
            result.
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, info: ControlAttachInfo
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._info = info

    @property
    def peer_node_id(self) -> str:
        """The verified iroh peer NodeId bound to this stream, lowercase hex."""
        return self._info.node_id

    @property
    def direct(self) -> bool:
        """True when the path is hole-punched direct, False when relayed."""
        return self._info.direct

    async def send_frame(self, payload: bytes) -> None:
        """Write one length-prefixed appctrl frame to the peer.

        Arguments:
            payload: The UTF-8 JSON message body (unframed).
        """
        await write_frame(self._writer, payload)

    async def recv_frame(self) -> bytes | None:
        """Read one length-prefixed appctrl frame, or None at a clean stream end."""
        return await read_frame(self._reader)

    async def aclose(self) -> None:
        """Close the control-stream connection."""
        self._writer.close()
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await self._writer.wait_closed()

    async def __aenter__(self) -> ControlStream:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


class SyncStream:
    """A raw ``sotto/sync/1`` stream to one phone after ``control.attach`` upgraded it.

    Implements :class:`orchestrator.sync.SyncStreamLike`. Frames are the 4-byte
    big-endian length-prefixed bodies of sync.md section 2.1 (8 MiB maximum), framed
    by :func:`orchestrator.sync.write_frame` and :func:`orchestrator.sync.read_frame`.
    The verified peer endpoint id the sidecar delivered at attach time is the peer's
    ``device_id`` and binds the whole stream to that one peer.

    Arguments:
        reader: The upgraded stream reader.
        writer: The upgraded stream writer.
        info: The peer identity and direct/relay disposition from the attach result.
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, info: ControlAttachInfo
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._info = info

    @property
    def peer_device_id(self) -> str:
        """The verified peer endpoint id, lowercase hex."""
        return self._info.node_id

    @property
    def direct(self) -> bool:
        """True when the path is hole-punched direct, False when relayed."""
        return self._info.direct

    async def send_frame(self, payload: bytes) -> None:
        """Write one length-prefixed sync frame to the peer.

        Arguments:
            payload: The UTF-8 JSON message body (unframed).

        Raises:
            FrameTooLargeError: The payload exceeds the 8 MiB maximum.
        """
        await sync.write_frame(self._writer, payload)

    async def recv_frame(self) -> bytes | None:
        """Read one length-prefixed sync frame, or None at a clean stream end.

        Raises:
            FrameTooLargeError: The announced length exceeds the 8 MiB maximum.
            asyncio.IncompleteReadError: The stream ended mid-frame.
        """
        return await sync.read_frame(self._reader)

    async def aclose(self) -> None:
        """Close the stream connection gracefully."""
        self._writer.close()
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await self._writer.wait_closed()

    def abort(self) -> None:
        """Close the connection abruptly, dropping any unsent bytes.

        ``wait_closed`` waits for the write buffer to drain, which a peer that is
        not reading never allows; aborting ends the transport at once and unblocks
        a pending read.
        """
        self._writer.transport.abort()

    async def __aenter__(self) -> SyncStream:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


class _TunnelContext:
    """Async context manager that opens a tunnel on enter and closes it on exit.

    Arguments:
        client: The owning client.
        node_id: The peer NodeId to dial.
        node_addr: Optional reachability hints.
    """

    def __init__(
        self, client: SidecarClient, node_id: str, node_addr: dict[str, Any] | None
    ) -> None:
        self._client = client
        self._node_id = node_id
        self._node_addr = node_addr
        self._tunnel: DataTunnel | None = None

    async def __aenter__(self) -> DataTunnel:
        self._tunnel = await self._client._do_open_tunnel(self._node_id, self._node_addr)
        return self._tunnel

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._tunnel is not None:
            await self._tunnel.aclose()

    def __await__(self) -> Any:
        return self._client._do_open_tunnel(self._node_id, self._node_addr).__await__()
