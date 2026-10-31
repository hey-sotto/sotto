# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Exceptions raised by the sidecar client.

The sidecar reports failures two ways (docs/specs/transport.md section 2.4): a
control response with ``ok:false`` carrying a machine ``code`` from a closed set,
and transport-level faults (the socket is down, the daemon restarted). This
module gives each a distinct exception so callers can branch on the failure mode
rather than parsing strings. RPC failures switch on :attr:`SidecarRPCError.code`,
never on the human message.
"""

from __future__ import annotations


class SidecarError(Exception):
    """Base class for every sidecar client failure."""


class SidecarUnavailableError(SidecarError):
    """The sidecar could not be reached or the connection was lost.

    Raised when the local socket cannot be opened within the connect budget, or
    when a connection drops (the daemon crashed or restarted) before a request
    completed. This is the transport-down signal, distinct from a well-formed RPC
    error the sidecar chose to return.
    """


class SidecarTimeoutError(SidecarError):
    """A request was sent but no response arrived within the deadline."""


class SidecarProtocolError(SidecarError):
    """The sidecar spoke the protocol incorrectly.

    Covers a line that is not valid JSON, a response missing the fields the
    contract requires, or a ``hello`` whose negotiated ``protocol_version`` falls
    outside the range the client offered.
    """


class SidecarAlpnMismatchError(SidecarError):
    """The sidecar answered an attach for one plane with a stream on another.

    ``control.attach`` with an ``alpn`` asks for the next stream on that plane, and
    the sidecar echoes the plane of the stream it hands over (transport.md 2.6). A
    sidecar that predates the sync ALPN ignores the request and hands over the next
    tool-control stream with no echo at all. Serving that stream as the requested
    plane would break it, so the client closes it and raises this instead.

    Arguments:
        requested: The ALPN the caller asked for.
        received: The ALPN the sidecar echoed, or None when it echoed none.
    """

    def __init__(self, requested: str, received: str | None) -> None:
        shown = "no alpn" if received is None else repr(received)
        super().__init__(f"asked the sidecar for {requested!r}, it answered with {shown}")
        self.requested = requested
        self.received = received


class SidecarRPCError(SidecarError):
    """The sidecar returned ``ok:false`` for a request (transport spec 2.4).

    Arguments:
        code: The machine-readable code from the closed set (for example
            ``peer_not_allowed`` or ``dial_failed``). Callers switch on this.
        message: The human-readable explanation; never used for control flow.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
