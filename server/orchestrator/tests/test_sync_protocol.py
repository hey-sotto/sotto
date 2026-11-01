# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The sync wire primitives: framing, change records, and the LWW rule.

Covers docs/specs/sync.md sections 2.1 (length-prefixed framing), 3 (identifier
scheme), 4 (the change record), and 4.1 (last-write-wins). The session engine that
uses these lives in :mod:`orchestrator.sync_engine` and is tested separately.
"""

from __future__ import annotations

import asyncio

import pytest

from orchestrator.sync import (
    MAX_SYNC_FRAME,
    SYNC_ALPN,
    SYNC_PROTOCOL_VERSION,
    Change,
    ChangeError,
    FrameTooLargeError,
    pack_frame,
    parent_of,
    read_frame,
    tool_toggle_id,
    wins,
    write_frame,
)

CHAT_ID = "0190d3a0-1111-7000-8000-000000000001"
MESSAGE_ID = "0190d3a0-2222-7000-8000-000000000002"
PROJECT_ID = "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f"
PHONE = "aa" * 32
MAC = "bb" * 32


def _message(**overrides: object) -> Change:
    """Build a valid message upsert, with per-test overrides."""
    change = Change(
        entity="message",
        id=MESSAGE_ID,
        op="upsert",
        updated_at=1719500000123,
        updated_by=PHONE,
        fields={
            "chat_id": CHAT_ID,
            "role": "user",
            "content": "What is left before the launch?",
            "created_at": 1719500000120,
        },
    )
    for key, value in overrides.items():
        setattr(change, key, value)
    return change


async def _echo_pair() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Return a reader/writer pair over a loopback socket that echoes bytes back.

    Writing a frame and reading it back exercises the real asyncio stream path
    (partial reads, buffering) rather than a hand-rolled in-memory double.
    """

    async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(4096):
            writer.write(data)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(_echo, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    return await asyncio.open_connection(host, port)


def test_alpn_and_version_are_the_spec_constants() -> None:
    """The ALPN and protocol version are the section 2 and 5.1 constants."""
    assert SYNC_ALPN == "sotto/sync/1"
    assert SYNC_PROTOCOL_VERSION == 1
    assert MAX_SYNC_FRAME == 8 * 1024 * 1024


def test_pack_frame_prefixes_a_big_endian_length() -> None:
    """A frame is a 4-byte big-endian length followed by the body (section 2.1)."""
    framed = pack_frame(b'{"type":"ping"}')
    assert framed[:4] == (15).to_bytes(4, "big")
    assert framed[4:] == b'{"type":"ping"}'


def test_pack_frame_refuses_a_body_over_the_ceiling() -> None:
    """A body past 8 MiB is refused before any byte is written (section 2.1)."""
    with pytest.raises(FrameTooLargeError):
        pack_frame(b"x" * (MAX_SYNC_FRAME + 1))


async def test_frames_round_trip_over_a_stream() -> None:
    """Written frames read back one message per frame, in order."""
    reader, writer = await _echo_pair()
    await write_frame(writer, b'{"type":"ping"}')
    await write_frame(writer, b'{"type":"pong"}')
    assert await read_frame(reader) == b'{"type":"ping"}'
    assert await read_frame(reader) == b'{"type":"pong"}'
    writer.close()


async def test_read_frame_returns_none_at_a_clean_close() -> None:
    """End of stream between frames is a clean close, not an error."""
    reader = asyncio.StreamReader()
    reader.feed_eof()
    assert await read_frame(reader) is None


async def test_read_frame_refuses_an_oversized_length_prefix() -> None:
    """An announced length past the ceiling is refused before allocation."""
    reader = asyncio.StreamReader()
    reader.feed_data((MAX_SYNC_FRAME + 1).to_bytes(4, "big"))
    with pytest.raises(FrameTooLargeError):
        await read_frame(reader)


def test_change_round_trips_through_the_wire_form() -> None:
    """A change record encodes to the section 4 shape and decodes back equal."""
    change = _message(seq=44120)
    wire = change.to_wire()
    assert wire == {
        "entity": "message",
        "id": MESSAGE_ID,
        "op": "upsert",
        "updated_at": 1719500000123,
        "updated_by": PHONE,
        "seq": 44120,
        "fields": {
            "chat_id": CHAT_ID,
            "role": "user",
            "content": "What is left before the launch?",
            "created_at": 1719500000120,
        },
    }
    assert Change.from_wire(wire) == change


def test_a_pushed_change_carries_no_seq_key() -> None:
    """`seq` is absent (not null) on a change the phone pushes (section 4)."""
    assert "seq" not in _message().to_wire()


def test_a_delete_carries_no_fields() -> None:
    """A delete omits `fields` entirely on the wire (section 4)."""
    wire = Change(
        entity="chat", id=CHAT_ID, op="delete", updated_at=1719500070000, updated_by=PHONE
    ).to_wire()
    assert "fields" not in wire
    assert Change.from_wire(wire).is_delete


def test_unknown_field_keys_survive_the_round_trip() -> None:
    """Additive keys pass through unchanged (section 13, forward compatibility)."""
    change = _message()
    change.fields = dict(change.fields or {}, future_key="keep me")
    assert Change.from_wire(change.to_wire()).fields["future_key"] == "keep me"


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ({"entity": "playlist"}, "entity"),
        ({"op": "patch"}, "op"),
        ({"id": ""}, "id"),
        ({"id": "not-a-uuid"}, "id"),
        ({"updated_at": "yesterday"}, "updated_at"),
        ({"updated_by": ""}, "updated_by"),
        ({"fields": None}, "fields"),
    ],
)
def test_malformed_changes_are_rejected_with_a_reason(
    mutation: dict[str, object], reason: str
) -> None:
    """A malformed record raises with the offending field named (section 5.6)."""
    wire = _message().to_wire()
    wire.update(mutation)
    with pytest.raises(ChangeError, match=reason):
        Change.from_wire(wire)


@pytest.mark.parametrize(
    "fields",
    [
        {"chat_id": CHAT_ID, "role": "wizard", "content": "hi", "created_at": 1},
        {"role": "user", "content": "hi", "created_at": 1},
        {"chat_id": CHAT_ID, "role": "user", "created_at": 1},
    ],
)
def test_message_field_schema_is_enforced(fields: dict[str, object]) -> None:
    """A message needs chat_id, a known role, and content (section 7.3)."""
    wire = _message().to_wire()
    wire["fields"] = fields
    with pytest.raises(ChangeError):
        Change.from_wire(wire)


def test_tool_toggle_id_encoding_is_derived_and_enforced() -> None:
    """A toggle id is `tool:{scope}:{tool_id}` and a mismatch is rejected (3, 12)."""
    assert tool_toggle_id("global", "send_sms") == "tool:global:send_sms"
    assert tool_toggle_id(PROJECT_ID, "calendar_write") == f"tool:{PROJECT_ID}:calendar_write"

    fields = {"tool_id": "send_sms", "scope": "global", "enabled": True, "confirm": "always"}
    good = Change(
        entity="tool_toggle",
        id="tool:global:send_sms",
        op="upsert",
        updated_at=1,
        updated_by=MAC,
        fields=fields,
    )
    assert Change.from_wire(good.to_wire()) == good

    wire = good.to_wire()
    wire["id"] = "tool:global:place_call"
    with pytest.raises(ChangeError, match="id"):
        Change.from_wire(wire)


def test_parent_of_maps_each_entity_to_its_cascade_owner() -> None:
    """Cascade ownership: chat to project, message to chat, scoped rows to project."""
    assert parent_of(_message()) == CHAT_ID
    assert (
        parent_of(
            Change(
                entity="chat",
                id=CHAT_ID,
                op="upsert",
                updated_at=1,
                updated_by=MAC,
                fields={"project_id": PROJECT_ID, "title": "Planning", "created_at": 1},
            )
        )
        == PROJECT_ID
    )
    assert (
        parent_of(
            Change(
                entity="chat",
                id=CHAT_ID,
                op="upsert",
                updated_at=1,
                updated_by=MAC,
                fields={"project_id": None, "title": "Loose", "created_at": 1},
            )
        )
        is None
    )
    assert (
        parent_of(
            Change(
                entity="memory",
                id=MESSAGE_ID,
                op="upsert",
                updated_at=1,
                updated_by=MAC,
                fields={"scope": PROJECT_ID, "content": "Prefers metric.", "created_at": 1},
            )
        )
        == PROJECT_ID
    )
    assert (
        parent_of(
            Change(
                entity="memory",
                id=MESSAGE_ID,
                op="upsert",
                updated_at=1,
                updated_by=MAC,
                fields={"scope": "global", "content": "Prefers metric.", "created_at": 1},
            )
        )
        is None
    )


def test_higher_updated_at_wins() -> None:
    """Rule 1: the higher LWW clock wins regardless of writer (section 4.1)."""
    stored = _message(updated_at=100, updated_by=MAC)
    assert wins(_message(updated_at=101, updated_by=PHONE), stored)
    assert not wins(_message(updated_at=99, updated_by=MAC), stored)


def test_equal_clock_breaks_on_higher_device_id() -> None:
    """Rule 2: an equal clock is broken by the lexicographically higher device."""
    stored = _message(updated_at=100, updated_by=PHONE)  # "aa..." < "bb..."
    assert wins(_message(updated_at=100, updated_by=MAC), stored)
    assert not wins(_message(updated_at=100, updated_by=PHONE), stored)


def test_delete_and_upsert_are_ordered_by_the_same_keys() -> None:
    """Rule 3: a newer delete beats an older edit and vice versa (section 4.1)."""
    stored_edit = _message(updated_at=100, updated_by=MAC)
    newer_delete = Change(
        entity="message", id=MESSAGE_ID, op="delete", updated_at=101, updated_by=PHONE
    )
    assert wins(newer_delete, stored_edit)

    stored_delete = Change(
        entity="message", id=MESSAGE_ID, op="delete", updated_at=100, updated_by=MAC
    )
    assert wins(_message(updated_at=101, updated_by=PHONE), stored_delete)


def test_anything_wins_against_nothing() -> None:
    """A first write for an id always wins: there is nothing stored to lose to."""
    assert wins(_message(), None)


@pytest.mark.parametrize(
    "tool_id", ["settings:wifi", "Send_SMS", "1call", "send-sms", "send sms", "x" * 65]
)
def test_a_tool_toggle_with_an_implausible_tool_id_is_rejected(tool_id: str) -> None:
    """A toggle's tool id must look like a registry name, or it would replicate everywhere.

    Registry names are lower-case snake case, so anything else (a colon, upper case,
    a hyphen, a leading digit, over 64 characters) is junk the log must not keep.
    """
    change = Change(
        entity="tool_toggle",
        id=tool_toggle_id("global", tool_id),
        op="upsert",
        updated_at=1,
        updated_by=MAC,
        fields={"tool_id": tool_id, "scope": "global", "enabled": False},
    )
    with pytest.raises(ChangeError, match="tool_id"):
        Change.from_wire(change.to_wire())


def test_a_tool_toggle_tombstone_with_an_implausible_tool_id_is_rejected() -> None:
    """A tombstone carries no fields, so its id's tool part is checked instead."""
    wire = {
        "entity": "tool_toggle",
        "id": "tool:global:" + "x" * 100,
        "op": "delete",
        "updated_at": 1,
        "updated_by": MAC,
    }
    with pytest.raises(ChangeError, match="tool_id"):
        Change.from_wire(wire)


def test_a_tool_toggle_scope_must_be_global_or_a_project_id() -> None:
    """A scope is the literal `global` or a canonical project id (section 7.4)."""
    change = Change(
        entity="tool_toggle",
        id=tool_toggle_id("home", "send_sms"),
        op="upsert",
        updated_at=1,
        updated_by=MAC,
        fields={"tool_id": "send_sms", "scope": "home", "enabled": False},
    )
    with pytest.raises(ChangeError, match="scope"):
        Change.from_wire(change.to_wire())


def test_the_longest_plausible_tool_id_is_accepted() -> None:
    """64 characters of snake case is still a plausible registry name."""
    tool_id = "a" + "b" * 63
    change = Change(
        entity="tool_toggle",
        id=tool_toggle_id(PROJECT_ID, tool_id),
        op="upsert",
        updated_at=1,
        updated_by=MAC,
        fields={"tool_id": tool_id, "scope": PROJECT_ID, "enabled": False},
    )
    assert Change.from_wire(change.to_wire()) == change
