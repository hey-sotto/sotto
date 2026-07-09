# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The app-level tool-control message plane, Python endpoint (tools.md section 3).

This is the orchestrator's half of the control channel the sidecar relays peer to
peer over iroh. It is deliberately a byte-for-byte mirror of the Rust
``sidecar/src/appctrl.rs``: the same length-prefixed framing, the same 1 MiB cap,
and the same message ``type`` strings and enum spellings, so the golden frames the
Rust round-trip tests pin decode here unchanged.

Framing is **length-prefixed JSON** (tools.md section 3.1), not NDJSON, because
tool arguments and results can contain newlines::

    [4-byte big-endian uint32 length N][N bytes of UTF-8 JSON]

One frame is exactly one message object. A frame past :data:`MAX_CTRL_FRAME` is a
protocol error refused before allocation, so a peer cannot drive the endpoint to
OOM with a huge length prefix.

The sidecar relays frames opaquely, so an unknown future ``type`` still crosses
the link; :func:`decode` returns the raw mapping and the caller matches on
``type``. Only the messages the orchestrator actually sends (``tool.invoke``,
``turn.cancel``) have typed encoders here; everything the phone sends is decoded
generically.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from typing import Any, Final

from orchestrator.model.types import RiskTier

# The maximum control-frame length, 1 MiB (tools.md section 3.1, appctrl.rs
# MAX_CTRL_FRAME). A larger payload is a protocol error, not something to buffer.
MAX_CTRL_FRAME: Final[int] = 1 << 20

# The current control-message protocol version (tools.md section 3.2). An absent
# ``v`` decodes to this, matching the Rust ``default_version``.
CTRL_PROTOCOL_VERSION: Final[int] = 1

# Control message ``type`` strings (tools.md section 3.2). The exact wire tags.
TOOL_INVOKE: Final = "tool.invoke"
TOOL_CONFIRM_REQUEST: Final = "tool.confirm_request"
TOOL_CONFIRM_DECISION: Final = "tool.confirm_decision"
TOOL_RESULT: Final = "tool.result"
TURN_CANCEL: Final = "turn.cancel"
CAPS_REPORT: Final = "caps.report"

# The runtime ``ToolSpec`` risk vocabulary (``low``/``med``/``high``) maps onto the
# wire vocabulary (``low``/``medium``/``high``, appctrl.rs ``Risk``). Only "med"
# differs, so the mapping is explicit rather than clever.
_RISK_TO_WIRE: dict[RiskTier, str] = {"low": "low", "med": "medium", "high": "high"}

# Crockford base32 alphabet for ULID rendering (no I, L, O, U).
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_message_id() -> str:
    """Return a fresh ULID, the recommended message id shape (tools.md 3.2).

    A ULID is a 48-bit millisecond timestamp followed by 80 bits of randomness,
    rendered as 26 Crockford base32 characters, so ids sort by creation time and
    stay collision-free without coordination.

    Returns:
        A 26-character ULID string.
    """
    value = (int(time.time() * 1000) << 80) | int.from_bytes(secrets.token_bytes(10), "big")
    out = bytearray(26)
    for index in range(25, -1, -1):
        out[index] = ord(_CROCKFORD[value & 0x1F])
        value >>= 5
    return out.decode("ascii")


def now_ts() -> float:
    """Return the current Unix time in seconds as a float (envelope ``ts``)."""
    return time.time()


def pack_frame(payload: bytes) -> bytes:
    """Prefix a JSON payload with its 4-byte big-endian length (tools.md 3.1).

    Arguments:
        payload: The UTF-8 JSON message body, at most :data:`MAX_CTRL_FRAME`
            bytes.

    Returns:
        The length prefix followed by the payload, ready to write to the stream.

    Raises:
        ValueError: The payload exceeds :data:`MAX_CTRL_FRAME`, so it is rejected
            before any bytes are emitted (the peer would refuse it mid-stream).
    """
    if len(payload) > MAX_CTRL_FRAME:
        raise ValueError("control frame exceeds the 1 MiB maximum")
    return len(payload).to_bytes(4, "big") + payload


async def write_frame(writer: asyncio.StreamWriter, payload: bytes) -> None:
    """Write one length-prefixed control frame and flush it.

    Arguments:
        writer: The stream to write the frame to (the raw passthrough writer).
        payload: The UTF-8 JSON message body, at most :data:`MAX_CTRL_FRAME`
            bytes.

    Raises:
        ValueError: The payload exceeds :data:`MAX_CTRL_FRAME`.
    """
    writer.write(pack_frame(payload))
    await writer.drain()


async def read_frame(reader: asyncio.StreamReader) -> bytes | None:
    """Read one length-prefixed control frame (tools.md 3.1).

    Returns None on a clean end of stream between frames (the peer closed), and
    raises when a length prefix announces a frame past :data:`MAX_CTRL_FRAME`, so
    an oversized claim is refused rather than allocated.

    Arguments:
        reader: The stream to read the frame from (the raw passthrough reader).

    Returns:
        The frame body bytes, or None at a clean end of stream.

    Raises:
        ValueError: The announced length exceeds :data:`MAX_CTRL_FRAME`.
        asyncio.IncompleteReadError: The stream ended mid-frame (a truncated body
            after a full length prefix).
    """
    try:
        len_buf = await reader.readexactly(4)
    except asyncio.IncompleteReadError as exc:
        # No bytes (a clean close) or a truncated prefix as the peer went away
        # ends the stream rather than surfacing as a hard error, matching the Rust
        # ``read_frame`` UnexpectedEof handling.
        if not exc.partial:
            return None
        raise
    length = int.from_bytes(len_buf, "big")
    if length > MAX_CTRL_FRAME:
        raise ValueError("control frame exceeds the 1 MiB maximum")
    return await reader.readexactly(length)


def decode(payload: bytes) -> dict[str, Any]:
    """Decode a control-frame body into its raw JSON mapping.

    Kept generic on purpose: the phone owns most message types, and an unknown
    future ``type`` must still parse so the reader can skip it rather than tear the
    stream down. The caller matches on ``type`` and reads the fields it needs.

    Arguments:
        payload: The frame body bytes.

    Returns:
        The decoded mapping.

    Raises:
        ValueError: The body is not a JSON object or has no string ``type``.
    """
    message = json.loads(payload)
    if not isinstance(message, dict):
        raise ValueError("control frame is not a JSON object")
    if not isinstance(message.get("type"), str):
        raise ValueError("control frame has no string 'type'")
    return message


def message_version(message: dict[str, Any]) -> int:
    """Return the protocol version of a decoded message, defaulting to 1.

    An absent ``v`` decodes to :data:`CTRL_PROTOCOL_VERSION`, matching the Rust
    ``default_version`` so a peer that omits the field is treated as v1.
    """
    version = message.get("v", CTRL_PROTOCOL_VERSION)
    return version if isinstance(version, int) else CTRL_PROTOCOL_VERSION


def _envelope(type_: str, *, turn_id: str | None) -> dict[str, Any]:
    """Build the shared message envelope (tools.md section 3.2)."""
    envelope: dict[str, Any] = {
        "type": type_,
        "v": CTRL_PROTOCOL_VERSION,
        "id": new_message_id(),
        "ts": now_ts(),
    }
    if turn_id is not None:
        envelope["turn_id"] = turn_id
    return envelope


def encode_tool_invoke(
    *,
    turn_id: str,
    invocation_id: str,
    tool: str,
    arguments: dict[str, Any],
    risk: RiskTier,
    requires_confirmation: bool,
    summary: str,
) -> bytes:
    """Encode a ``tool.invoke`` frame body (Mac to phone, tools.md section 3.3).

    Arguments:
        turn_id: The agent turn this invocation belongs to, for cancellation.
        invocation_id: Equals the model ``tool_calls[].id``; correlates the result.
        tool: The tool ``name``.
        arguments: The parsed, schema-validated arguments the model supplied.
        risk: The resolved runtime risk tier, mapped to the wire spelling.
        requires_confirmation: Whether the phone must obtain human approval first.
        summary: A plain-text one-line summary for the confirmation card.

    Returns:
        The UTF-8 JSON frame body (unframed; pass to :func:`write_frame`).
    """
    body = _envelope(TOOL_INVOKE, turn_id=turn_id)
    body.update(
        invocation_id=invocation_id,
        tool=tool,
        arguments=arguments,
        risk=_RISK_TO_WIRE[risk],
        requires_confirmation=requires_confirmation,
        summary=summary,
    )
    return json.dumps(body).encode("utf-8")


def encode_turn_cancel(*, turn_id: str, reason: str) -> bytes:
    """Encode a ``turn.cancel`` frame body (either direction, tools.md 3.7).

    Arguments:
        turn_id: The agent turn to abandon.
        reason: One of ``barge_in``, ``user_cancel``, ``timeout``, ``error``.

    Returns:
        The UTF-8 JSON frame body (unframed; pass to :func:`write_frame`).
    """
    body = _envelope(TURN_CANCEL, turn_id=turn_id)
    body["reason"] = reason
    return json.dumps(body).encode("utf-8")
