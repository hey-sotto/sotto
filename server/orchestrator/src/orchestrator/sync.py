# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The sync wire: framing, the change record, and the last-write-wins rule.

This is the protocol half of ``docs/specs/sync.md``: the length-prefixed framing
of section 2.1, the change record of section 4 with its per-entity field schemas
from section 7, and the deterministic LWW comparison of section 4.1. It owns no
persistence and no session state, so the phone-facing session engine
(:mod:`orchestrator.sync_engine`) and the canonical store
(:mod:`orchestrator.sync_store`) both build on exactly one definition of the wire.

Framing is length-prefixed JSON, deliberately the same shape as the tool-control
plane (:mod:`orchestrator.appctrl`) but with the 8 MiB sync ceiling::

    [4-byte big-endian uint32 length N][N bytes of UTF-8 JSON]

One frame is exactly one message object, so the sidecar stays a transparent relay
and a message may contain newlines.

Validation is strict on the closed parts of the contract (the five entities, the
op vocabulary, the required per-entity fields, the ``tool_toggle`` id encoding)
and permissive on the open parts: unknown ``fields`` keys are preserved verbatim
so an additive change from a newer peer survives a round trip (section 13).

One deliberate deviation from section 3 is documented here rather than silently
implemented: ids are validated as canonical 36-character hyphenated UUID strings,
not specifically as UUIDv7. The Mac's existing chat and project rows predate this
contract and were minted as UUIDv4, so a version check would reject the canonical
store's own history. The encoding, which is what the wire and both key-value
stores depend on, is enforced.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol

# The iroh ALPN carrying sync sessions (sync.md section 2). Distinct from the
# chat data plane and the tool-control plane; the integer is the breaking-change
# knob for the whole protocol.
SYNC_ALPN: Final[str] = "sotto/sync/1"

# The protocol version echoed in ``hello`` / ``hello_ack`` (section 5.1).
SYNC_PROTOCOL_VERSION: Final[int] = 1

# Maximum frame body, 8 MiB (section 2.1). A larger announced length is refused
# before allocation, so a peer cannot drive the orchestrator to OOM.
MAX_SYNC_FRAME: Final[int] = 8 * 1024 * 1024

# The five synced entities (section 1). Exactly these, plus tombstones over them.
ENTITIES: Final[frozenset[str]] = frozenset({"project", "chat", "message", "tool_toggle", "memory"})

# The message roles a synced message may carry (section 7.3).
MESSAGE_ROLES: Final[frozenset[str]] = frozenset({"user", "assistant", "system", "tool"})

# The per-toggle confirmation vocabulary (section 7.4).
CONFIRM_VALUES: Final[frozenset[str]] = frozenset({"always", "never", "default"})

# Message ``type`` strings (section 5). The exact wire tags.
HELLO: Final = "hello"
HELLO_ACK: Final = "hello_ack"
PULL: Final = "pull"
BATCH: Final = "batch"
PUSH: Final = "push"
PUSH_ACK: Final = "push_ack"
PING: Final = "ping"
PONG: Final = "pong"
ERROR: Final = "error"

# The closed set of error codes (section 5.8).
type ErrorCode = Literal[
    "unauthorized",
    "protocol_version",
    "frame_too_large",
    "bad_request",
    "push_too_large",
    "internal",
]

# The literal scope meaning "not scoped to a project" for toggles and memories.
GLOBAL_SCOPE: Final[str] = "global"

# Canonical 36-character hyphenated UUID, lowercase (section 3).
_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

TOOL_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
"""A plausible registry tool name: lower-case snake case, at most 64 characters.

A toggle for anything else is refused at the codec, so junk never enters the log
and replicates to every phone (section 7.4).
"""


class FrameTooLargeError(ValueError):
    """A frame body exceeds :data:`MAX_SYNC_FRAME` (section 2.1)."""


class ChangeError(ValueError):
    """A change record is malformed; the message names the offending field.

    The session turns this into a ``rejected`` push result carrying the message as
    its ``reason`` (section 5.6), so the text is part of the peer-visible contract
    and should name the field it is about.
    """


class SyncStreamLike(Protocol):
    """One peer-bound stream of sync frames.

    The production implementation is an attached ``sotto/sync/1`` iroh stream
    surfaced by the sidecar; tests substitute an in-memory duplex, so the session
    engine never depends on a socket. ``peer_device_id`` is the verified endpoint
    id the sidecar delivered at attach time, which is the peer's ``device_id``
    (section 2) and the only authorization this plane has.
    """

    @property
    def peer_device_id(self) -> str:
        """The verified peer endpoint id."""

    async def send_frame(self, payload: bytes) -> None:
        """Write one frame body to the peer."""

    async def recv_frame(self) -> bytes | None:
        """Read one frame body, or None at a clean end of stream."""

    async def aclose(self) -> None:
        """Close the stream gracefully (may wait on a peer that is not reading)."""

    def abort(self) -> None:
        """Close the stream abruptly, discarding unsent bytes; never waits.

        A graceful close waits for the write buffer to drain, which a stalled peer
        never allows, so a session that gives up on a peer must abort.
        """


def now_ms() -> int:
    """Return the current Unix time in integer milliseconds (the LWW clock)."""
    return int(time.time() * 1000)


def new_uuid7() -> str:
    """Return a fresh UUIDv7 as the canonical 36-character lowercase string.

    UUIDv7 is required rather than v4 (section 3) so ids sort by creation time,
    which gives rows a stable natural order and keeps B-tree inserts local on both
    SQLite and Postgres. The layout is RFC 9562: a 48-bit millisecond timestamp,
    the version nibble, 12 random bits, the variant bits, then 62 random bits.
    ``uuid.uuid7`` is not available on the 3.13 floor this package targets, so the
    layout is built here.

    Returns:
        The canonical hyphenated UUIDv7 string.
    """
    random_bits = secrets.token_bytes(10)
    value = (now_ms() & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= (int.from_bytes(random_bits[:2], "big") & 0x0FFF) << 64
    value |= 0b10 << 62
    value |= int.from_bytes(random_bits[2:], "big") & ((1 << 62) - 1)
    return str(uuid.UUID(int=value))


def tool_toggle_id(scope: str, tool_id: str) -> str:
    """Return the deterministic ``tool_toggle`` id for a (scope, tool) pair.

    Both devices must name a toggle identically for LWW to converge instead of
    duplicating, so the id is derived rather than random (section 3).

    Arguments:
        scope: The literal ``global`` or a project id.
        tool_id: The tool's registry id.

    Returns:
        The ``tool:{scope}:{tool_id}`` id.
    """
    return f"tool:{scope}:{tool_id}"


def pack_frame(payload: bytes) -> bytes:
    """Prefix a JSON payload with its 4-byte big-endian length (section 2.1).

    Arguments:
        payload: The UTF-8 JSON message body, at most :data:`MAX_SYNC_FRAME`
            bytes.

    Returns:
        The length prefix followed by the payload.

    Raises:
        FrameTooLargeError: The payload exceeds :data:`MAX_SYNC_FRAME`, so it is
            refused before any byte is emitted (the peer would close on it).
    """
    if len(payload) > MAX_SYNC_FRAME:
        raise FrameTooLargeError("sync frame exceeds the 8 MiB maximum")
    return len(payload).to_bytes(4, "big") + payload


async def write_frame(writer: asyncio.StreamWriter, payload: bytes) -> None:
    """Write one length-prefixed sync frame and flush it.

    Arguments:
        writer: The stream to write to.
        payload: The UTF-8 JSON message body.

    Raises:
        FrameTooLargeError: The payload exceeds :data:`MAX_SYNC_FRAME`.
    """
    writer.write(pack_frame(payload))
    await writer.drain()


async def read_frame(reader: asyncio.StreamReader) -> bytes | None:
    """Read one length-prefixed sync frame (section 2.1).

    Arguments:
        reader: The stream to read from.

    Returns:
        The frame body bytes, or None at a clean end of stream between frames.

    Raises:
        FrameTooLargeError: The announced length exceeds :data:`MAX_SYNC_FRAME`;
            the body is never allocated.
        asyncio.IncompleteReadError: The stream ended mid-frame.
    """
    try:
        header = await reader.readexactly(4)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise
    length = int.from_bytes(header, "big")
    if length > MAX_SYNC_FRAME:
        raise FrameTooLargeError("sync frame exceeds the 8 MiB maximum")
    return await reader.readexactly(length)


@dataclass(slots=True)
class Change:
    """One change record: the only shape that crosses the wire (section 4).

    Arguments:
        entity: One of :data:`ENTITIES`.
        id: The entity id (section 3).
        op: ``upsert`` or ``delete``.
        updated_at: The LWW clock, Unix milliseconds stamped by the writer.
        updated_by: The writer's ``device_id`` (endpoint id), the LWW tiebreaker.
        seq: The global sync sequence, assigned by the Mac. Absent on a change the
            phone pushes and present on every change the Mac emits.
        fields: The per-entity payload (section 7), present only for ``upsert``.
    """

    entity: str
    id: str
    op: str
    updated_at: int
    updated_by: str
    seq: int | None = None
    fields: dict[str, Any] | None = None

    @property
    def is_delete(self) -> bool:
        """Whether this record is a tombstone rather than an upsert."""
        return self.op == "delete"

    def to_wire(self) -> dict[str, Any]:
        """Render the record in its section 4 wire form.

        ``seq`` and ``fields`` are omitted rather than sent as null when they do
        not apply, matching the spec's examples: a pushed change carries no seq
        and a delete carries no fields.

        Returns:
            The JSON-ready mapping.
        """
        wire: dict[str, Any] = {
            "entity": self.entity,
            "id": self.id,
            "op": self.op,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
        }
        if self.seq is not None:
            wire["seq"] = self.seq
        if not self.is_delete:
            wire["fields"] = dict(self.fields or {})
        return wire

    @classmethod
    def from_wire(cls, wire: object) -> Change:
        """Parse and validate one change record from its wire form.

        Arguments:
            wire: The decoded JSON object.

        Returns:
            The validated change record.

        Raises:
            ChangeError: The record is malformed; the message names the field.
        """
        if not isinstance(wire, dict):
            raise ChangeError("change record is not a JSON object")
        change = cls(
            entity=_require_str(wire, "entity"),
            id=_require_str(wire, "id"),
            op=_require_str(wire, "op"),
            updated_at=_require_int(wire, "updated_at"),
            updated_by=_require_str(wire, "updated_by"),
            seq=_optional_int(wire, "seq"),
            fields=_optional_fields(wire),
        )
        validate_change(change)
        return change


def validate_change(change: Change) -> None:
    """Validate a change record against sections 3, 4, and 7.

    Arguments:
        change: The record to validate.

    Raises:
        ChangeError: The record is malformed; the message names the field.
    """
    if change.entity not in ENTITIES:
        raise ChangeError(f"unknown entity: {change.entity!r}")
    if change.op not in ("upsert", "delete"):
        raise ChangeError(f"unknown op: {change.op!r}")
    if not change.updated_by:
        raise ChangeError("updated_by is required")
    if change.is_delete:
        _validate_id(change.entity, change.id, fields=None)
        return
    if change.fields is None:
        raise ChangeError("fields is required on an upsert")
    _FIELD_VALIDATORS[change.entity](change.fields)
    _validate_id(change.entity, change.id, fields=change.fields)


def wins(incoming: Change, stored: Change | None) -> bool:
    """Return whether ``incoming`` beats ``stored`` under LWW (section 4.1).

    Higher ``updated_at`` wins; an equal clock is broken by the lexicographically
    higher ``updated_by``, so both devices reach the same verdict regardless of
    arrival order. A delete and an upsert are ordered by the same two keys. A tie
    on both keys loses, which is what makes re-applying a change idempotent.

    Arguments:
        incoming: The candidate change.
        stored: The currently stored record for the same id, or None if there is
            none (in which case the candidate always wins).

    Returns:
        True when the incoming change should replace the stored record.
    """
    if stored is None:
        return True
    return (incoming.updated_at, incoming.updated_by) > (stored.updated_at, stored.updated_by)


def parent_of(change: Change) -> str | None:
    """Return the id of the entity a change cascades from (section 9.1).

    A chat belongs to a project, a message to a chat, and a project-scoped toggle
    or memory to its project. A global toggle, a global memory, a project, and a
    project-less chat have no cascade parent.

    Arguments:
        change: The change whose owner to resolve. A delete carries no fields, so
            it has no derivable parent; the store keeps the parent recorded when
            the row was last upserted.

    Returns:
        The parent entity id, or None.
    """
    fields = change.fields
    if fields is None:
        return None
    if change.entity == "chat":
        parent = fields.get("project_id")
        return parent if isinstance(parent, str) else None
    if change.entity == "message":
        parent = fields.get("chat_id")
        return parent if isinstance(parent, str) else None
    if change.entity in ("tool_toggle", "memory"):
        scope = fields.get("scope")
        if isinstance(scope, str) and scope != GLOBAL_SCOPE:
            return scope
    return None


def _require_str(wire: dict[str, Any], key: str) -> str:
    """Return a required non-empty string field, or raise naming it."""
    value = wire.get(key)
    if not isinstance(value, str) or not value:
        raise ChangeError(f"{key} must be a non-empty string")
    return value


def _require_int(wire: dict[str, Any], key: str) -> int:
    """Return a required integer field, or raise naming it."""
    value = wire.get(key)
    # bool is an int subclass in Python; a boolean clock is a malformed record.
    if not isinstance(value, int) or isinstance(value, bool):
        raise ChangeError(f"{key} must be an integer")
    return value


def _optional_int(wire: dict[str, Any], key: str) -> int | None:
    """Return an optional integer field, or None when absent or null."""
    if wire.get(key) is None:
        return None
    return _require_int(wire, key)


def _optional_fields(wire: dict[str, Any]) -> dict[str, Any] | None:
    """Return the ``fields`` payload, or None when absent or null."""
    if "fields" not in wire or wire["fields"] is None:
        return None
    fields = wire["fields"]
    if not isinstance(fields, dict):
        raise ChangeError("fields must be a JSON object")
    return dict(fields)


def _validate_id(entity: str, entity_id: str, *, fields: dict[str, Any] | None) -> None:
    """Validate an entity id's encoding (section 3).

    Every entity but ``tool_toggle`` is keyed by a canonical hyphenated UUID. A
    toggle is keyed by the deterministic ``tool:{scope}:{tool_id}`` encoding, and
    on an upsert that encoding must agree with the fields it carries, so the same
    switch on two devices converges instead of forking.
    """
    if entity != "tool_toggle":
        if not _UUID_RE.match(entity_id):
            raise ChangeError(f"id must be a canonical UUID string, got {entity_id!r}")
        return
    # Split at most twice: a tool id may itself contain a colon, and the encoding
    # is prefix, scope, then the rest verbatim.
    parts = entity_id.split(":", 2)
    if len(parts) != 3 or parts[0] != "tool" or not parts[1] or not parts[2]:
        raise ChangeError(f"tool_toggle id must be tool:{{scope}}:{{tool_id}}, got {entity_id!r}")
    _validate_toggle_key(parts[1], parts[2])
    if fields is None:
        return
    expected = tool_toggle_id(str(fields["scope"]), str(fields["tool_id"]))
    if entity_id != expected:
        raise ChangeError(f"tool_toggle id {entity_id!r} does not encode its fields ({expected!r})")


def _validate_project(fields: dict[str, Any]) -> None:
    """Validate a ``project`` payload (section 7.1)."""
    _string(fields, "name", allow_empty=False)
    _string(fields, "instructions", allow_empty=True, required=False)
    overrides = fields.get("tool_overrides", {})
    if not isinstance(overrides, dict) or not all(isinstance(v, bool) for v in overrides.values()):
        raise ChangeError("tool_overrides must map tool ids to booleans")
    _timestamp(fields, "created_at")


def _validate_chat(fields: dict[str, Any]) -> None:
    """Validate a ``chat`` payload (section 7.2)."""
    project_id = fields.get("project_id")
    if project_id is not None and not isinstance(project_id, str):
        raise ChangeError("project_id must be a project id or null")
    _string(fields, "title", allow_empty=True)
    _timestamp(fields, "created_at")


def _validate_message(fields: dict[str, Any]) -> None:
    """Validate a ``message`` payload (section 7.3)."""
    _string(fields, "chat_id", allow_empty=False)
    role = fields.get("role")
    if role not in MESSAGE_ROLES:
        raise ChangeError(f"role must be one of {sorted(MESSAGE_ROLES)}, got {role!r}")
    _string(fields, "content", allow_empty=True)
    _timestamp(fields, "created_at")
    tool_calls = fields.get("tool_calls")
    if tool_calls is not None and not isinstance(tool_calls, list):
        raise ChangeError("tool_calls must be an array or null")
    tool_call_id = fields.get("tool_call_id")
    if tool_call_id is not None and not isinstance(tool_call_id, str):
        raise ChangeError("tool_call_id must be a string or null")


def _validate_tool_toggle(fields: dict[str, Any]) -> None:
    """Validate a ``tool_toggle`` payload (section 7.4)."""
    _string(fields, "tool_id", allow_empty=False)
    _string(fields, "scope", allow_empty=False)
    _validate_toggle_key(fields["scope"], fields["tool_id"])
    if not isinstance(fields.get("enabled"), bool):
        raise ChangeError("enabled must be a boolean")
    confirm = fields.get("confirm", "default")
    if confirm not in CONFIRM_VALUES:
        raise ChangeError(f"confirm must be one of {sorted(CONFIRM_VALUES)}, got {confirm!r}")


def _validate_toggle_key(scope: str, tool_id: str) -> None:
    """Validate a toggle's scope and tool id (sections 3, 7.4)."""
    if not TOOL_ID_RE.match(tool_id):
        raise ChangeError(
            f"tool_id must be lower-case snake case of at most 64 characters, got {tool_id[:64]!r}"
        )
    if scope != GLOBAL_SCOPE and not _UUID_RE.match(scope):
        raise ChangeError(f"scope must be 'global' or a project id, got {scope[:64]!r}")


def _validate_memory(fields: dict[str, Any]) -> None:
    """Validate a ``memory`` payload (section 7.5)."""
    _string(fields, "scope", allow_empty=False)
    _string(fields, "content", allow_empty=True)
    _timestamp(fields, "created_at")


# Per-entity field validators (section 7), keyed by entity name.
_FIELD_VALIDATORS: Final[dict[str, Callable[[dict[str, Any]], None]]] = {
    "project": _validate_project,
    "chat": _validate_chat,
    "message": _validate_message,
    "tool_toggle": _validate_tool_toggle,
    "memory": _validate_memory,
}


def _string(fields: dict[str, Any], key: str, *, allow_empty: bool, required: bool = True) -> None:
    """Validate that a field is a string, optionally allowing empty or absent."""
    if key not in fields:
        if required:
            raise ChangeError(f"{key} is required")
        return
    value = fields[key]
    if not isinstance(value, str) or (not allow_empty and not value):
        raise ChangeError(f"{key} must be a{'' if allow_empty else ' non-empty'} string")


def _timestamp(fields: dict[str, Any], key: str) -> None:
    """Validate that a field is an integer millisecond timestamp."""
    value = fields.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ChangeError(f"{key} must be an integer millisecond timestamp")
