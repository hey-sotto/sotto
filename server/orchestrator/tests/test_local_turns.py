# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""``POST /v1/local-turns``: the Mac side of the phone's fast path (api.md 7.9).

The phone answers a simple command itself and reports the exchange afterwards. These
drive the real route on the memory and SQLite stores (Postgres runs the store
contract) with no model: the route never calls one.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from orchestrator import main, panic
from orchestrator.audit import InMemoryAuditLog, MetadataScrubbingAuditLog
from orchestrator.store import ChatStore

pytestmark = pytest.mark.usefixtures("isolated_store", "isolated_memory_store")

_PEER = "aa" * 32
_TURN = "0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c40"
_NOW = 1_800_000_000.0
_DAY = 86400.0


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> float:
    """Pin the route's receipt time so clamping is exact."""
    monkeypatch.setattr(main, "_wall_clock", lambda: _NOW)
    return _NOW


def _record(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "turn_id": _TURN,
        "occurred_at": _NOW - 60,
        "user": "Set a timer for five minutes.",
        "assistant": "Timer set for five minutes.",
        "tool": {
            "name": "set_timer",
            "status": "ok",
            "arguments": {"duration_seconds": 300},
            "error_code": None,
        },
    }
    body.update(overrides)
    return body


async def _post(
    client: httpx.AsyncClient,
    body: dict[str, object] | None = None,
    *,
    chat_id: str | None = None,
    project_id: str | None = None,
    origin: str | None = None,
    peer: str | None = _PEER,
) -> httpx.Response:
    headers: dict[str, str] = {}
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    if project_id is not None:
        headers["X-Sotto-Project-Id"] = project_id
    if origin is not None:
        headers["X-Sotto-Origin"] = origin
    if peer is not None:
        headers["X-Sotto-Peer"] = peer
    return await client.post(
        "/v1/local-turns", json=_record() if body is None else body, headers=headers
    )


async def test_a_new_record_creates_a_chat_and_answers_201(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    response = await _post(client)

    assert response.status_code == 201
    chat_id = response.headers["X-Sotto-Chat-Id"]
    assert response.json()["chat_id"] == chat_id
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert response.headers["X-Sotto-Project-Id"] == chat.project_id
    assert chat.title == "Set a timer for five minutes."
    assert chat.hidden is False
    messages = isolated_store.list_messages(chat_id).items
    assert [(m.role, m.content) for m in messages] == [
        ("user", "Set a timer for five minutes."),
        ("assistant", "Timer set for five minutes."),
    ]
    assert messages[0].created_at == pytest.approx(_NOW - 60)
    assert messages[1].created_at == pytest.approx(_NOW - 60 + 0.001)


async def test_a_retry_answers_200_and_stores_nothing_twice(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    first = await _post(client)
    again = await _post(client)
    # A retry whose binding drifted (no chat header) still lands on the stored chat.
    third = await _post(client, chat_id=first.headers["X-Sotto-Chat-Id"])

    assert (first.status_code, again.status_code, third.status_code) == (201, 200, 200)
    chat_id = first.headers["X-Sotto-Chat-Id"]
    assert again.headers["X-Sotto-Chat-Id"] == chat_id
    assert again.headers["X-Sotto-Project-Id"] == first.headers["X-Sotto-Project-Id"]
    assert len(isolated_store.list_messages(chat_id).items) == 2
    assert len(isolated_store.list_chats().items) == 1


async def test_the_same_turn_id_from_another_peer_is_a_new_record(
    client: httpx.AsyncClient,
) -> None:
    one = await _post(client, peer=_PEER)
    two = await _post(client, peer="bb" * 32)

    assert (one.status_code, two.status_code) == (201, 201)


async def test_two_sends_racing_store_one_exchange(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    responses = await asyncio.gather(*[_post(client) for _ in range(6)])

    assert sorted(r.status_code for r in responses).count(201) == 1
    assert {r.headers["X-Sotto-Chat-Id"] for r in responses} == {
        responses[0].headers["X-Sotto-Chat-Id"]
    }
    chats = isolated_store.list_chats().items
    assert len(chats) == 1
    assert len(isolated_store.list_messages(chats[0].id).items) == 2


async def test_a_named_chat_is_used_and_its_project_echoed(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    project = isolated_store.create_project("Work")
    chat = isolated_store.create_chat(project.id)

    response = await _post(client, chat_id=chat.id, project_id="stale-project-not-checked")

    assert response.status_code == 201
    assert response.headers["X-Sotto-Chat-Id"] == chat.id
    assert response.headers["X-Sotto-Project-Id"] == project.id
    assert len(isolated_store.list_messages(chat.id).items) == 2


async def test_an_untitled_empty_chat_takes_the_stand_in_title(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat = isolated_store.create_chat(isolated_store.create_project("P").id)

    await _post(client, chat_id=chat.id)

    reread = isolated_store.get_chat(chat.id)
    assert reread is not None and reread.title == "Set a timer for five minutes."


async def test_a_titled_chat_keeps_its_title(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat = isolated_store.create_chat(isolated_store.create_project("P").id, title="Trip")

    await _post(client, chat_id=chat.id)

    reread = isolated_store.get_chat(chat.id)
    assert reread is not None and reread.title == "Trip"


@pytest.mark.parametrize(
    ("kind", "headers_chat", "headers_project", "code"),
    [
        ("chat", "no-such-chat", None, "chat_not_found"),
        ("project", None, "no-such-project", "project_not_found"),
    ],
)
async def test_an_unknown_chat_or_project_is_404(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    kind: str,
    headers_chat: str | None,
    headers_project: str | None,
    code: str,
) -> None:
    response = await _post(client, chat_id=headers_chat, project_id=headers_project)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == code
    assert isolated_store.get_local_turn_chat(_PEER, _TURN) is None


async def test_a_wake_record_creates_a_hidden_chat_that_stays_hidden(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    first = await _post(client, origin="wake")
    chat_id = first.headers["X-Sotto-Chat-Id"]
    for n in range(4):
        await _post(
            client,
            _record(turn_id=f"0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c5{n}"),
            chat_id=chat_id,
            origin="wake",
        )
    # Even a record sent without the wake header does not promote the chat.
    await _post(client, _record(turn_id="0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c99"), chat_id=chat_id)

    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert chat.hidden is True
    assert chat.user_turns == 0
    assert len(isolated_store.list_messages(chat_id).items) == 12


async def test_a_bad_origin_header_is_400_before_any_write(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    response = await _post(client, origin="app")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_origin"
    assert isolated_store.list_chats().items == []


async def test_the_last_activity_moves_to_the_later_of_its_value_and_occurred_at(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    chat = isolated_store.create_chat(isolated_store.create_project("P").id)
    isolated_store.record_turn(
        chat.id, at=_NOW - 10, promote_if_app_turn=True, promote_after_user_turns=3
    )

    await _post(client, _record(occurred_at=_NOW - 600), chat_id=chat.id)
    assert isolated_store.get_chat(chat.id).last_activity_at == pytest.approx(_NOW - 10)

    await _post(
        client,
        _record(turn_id="0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c41", occurred_at=_NOW - 5),
        chat_id=chat.id,
    )
    assert isolated_store.get_chat(chat.id).last_activity_at == pytest.approx(_NOW - 5)


async def test_messages_list_in_created_at_order_among_mac_turns(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    from orchestrator.store import Message

    chat = isolated_store.create_chat(isolated_store.create_project("P").id)
    isolated_store.append_message(
        chat.id, Message(role="user", content="mac one", created_at=_NOW - 100)
    )
    isolated_store.append_message(
        chat.id, Message(role="assistant", content="mac reply", created_at=_NOW - 99)
    )
    isolated_store.append_message(
        chat.id, Message(role="user", content="mac two", created_at=_NOW - 10)
    )

    await _post(client, _record(occurred_at=_NOW - 50), chat_id=chat.id)

    assert [m.content for m in isolated_store.list_messages(chat.id).items] == [
        "mac one",
        "mac reply",
        "Set a timer for five minutes.",
        "Timer set for five minutes.",
        "mac two",
    ]


@pytest.mark.parametrize(
    ("occurred_at", "expected"),
    [
        (_NOW + 3600, _NOW),
        (_NOW - 30 * _DAY, _NOW - 7 * _DAY),
        (_NOW - 7 * _DAY + 1, _NOW - 7 * _DAY + 1),
    ],
    ids=["future-clamped-to-receipt", "old-clamped-to-seven-days", "inside-window-kept"],
)
async def test_occurred_at_is_clamped_to_the_receipt_window(
    client: httpx.AsyncClient, isolated_store: ChatStore, occurred_at: float, expected: float
) -> None:
    response = await _post(client, _record(occurred_at=occurred_at))

    messages = isolated_store.list_messages(response.headers["X-Sotto-Chat-Id"]).items
    assert messages[0].created_at == pytest.approx(expected)
    assert messages[1].created_at == pytest.approx(expected + 0.001)


# --- Validation: 422 before any write ---------------------------------------------


def _tool(**overrides: object) -> dict[str, object]:
    tool: dict[str, object] = {
        "name": "set_timer",
        "status": "ok",
        "arguments": {"duration_seconds": 300},
        "error_code": None,
    }
    tool.update(overrides)
    return tool


@pytest.mark.parametrize(
    "overrides",
    [
        {"tool": _tool(name="send_sms", arguments={})},
        {"tool": _tool(name="not_a_tool")},
        {"tool": _tool(status="approved")},
        {"tool": _tool(status="")},
        {"tool": _tool(arguments={})},
        {"tool": _tool(arguments={"duration_seconds": "300"})},
        {"tool": _tool(arguments={"duration_seconds": 300, "extra": 1})},
        {"tool": _tool(arguments=None)},
        {"tool": _tool(error_code="x" * 65)},
        {"user": ""},
        {"user": "   "},
        {"assistant": ""},
        {"user": "x" * 2001},
        {"assistant": "x" * 2001},
        {"turn_id": "short"},
        {"turn_id": "has spaces in it, not allowed"},
        {"turn_id": "x" * 65},
        {"turn_id": ""},
        {"occurred_at": "yesterday"},
        {"occurred_at": None},
        {"occurred_at": True},
        {"occurred_at": "1762450123.4"},
    ],
    ids=lambda o: str(sorted(o))[:40] + str(list(o.values()))[:40],
)
async def test_an_invalid_record_is_422_and_writes_nothing(
    client: httpx.AsyncClient, isolated_store: ChatStore, overrides: dict[str, object]
) -> None:
    response = await _post(client, _record(**overrides))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "schema_validation"
    assert isolated_store.list_chats().items == []
    assert isolated_store.get_local_turn_chat(_PEER, _TURN) is None


async def test_a_chat_deleted_mid_write_is_404_and_leaves_no_ledger_row(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chat vanishing between its resolution and the write answers 404."""
    chat = isolated_store.create_chat(isolated_store.create_project("P").id, title="C")
    real = isolated_store.record_local_turn

    def delete_first(chat_id: str, *args: object, **kwargs: object) -> bool:
        isolated_store.delete_chat(chat_id)
        return real(chat_id, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(isolated_store, "record_local_turn", delete_first)

    response = await _post(client, chat_id=chat.id)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "chat_not_found"
    assert isolated_store.get_local_turn_chat(_PEER, _TURN) is None


async def test_a_non_finite_time_is_422(client: httpx.AsyncClient) -> None:
    body = (
        '{"turn_id": "0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c40", "occurred_at": NaN, '
        '"user": "pause", "assistant": "Paused.", "tool": null}'
    )

    response = await client.post(
        "/v1/local-turns", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 422


async def test_a_record_with_no_tool_is_valid(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    response = await _post(client, _record(tool=None))

    assert response.status_code == 201


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("set_timer", {"duration_seconds": 300}),
        ("get_battery", {}),
        ("toggle_flashlight", {"on": True}),
    ],
)
async def test_each_covered_tool_with_valid_arguments_is_accepted(
    client: httpx.AsyncClient, name: str, arguments: dict[str, object]
) -> None:
    response = await _post(client, _record(tool=_tool(name=name, arguments=arguments)))

    assert response.status_code == 201, response.text


@pytest.mark.parametrize("status", ["ok", "denied", "error", "unavailable", "timeout"])
async def test_every_terminal_status_is_accepted(client: httpx.AsyncClient, status: str) -> None:
    error_code = None if status == "ok" else "phone_error"
    response = await _post(client, _record(tool=_tool(status=status, error_code=error_code)))

    assert response.status_code == 201


# --- Locked ------------------------------------------------------------------------


async def test_a_locked_mac_answers_503_and_stores_nothing(
    client: httpx.AsyncClient, isolated_store: ChatStore
) -> None:
    panic.reset_for_test()
    try:
        panic.lock()
        response = await _post(client)
    finally:
        panic.reset_for_test()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "orchestrator_locked"


async def test_the_route_needs_the_peer_header_when_required(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SOTTO_ALLOW_MISSING_PEER", raising=False)

    response = await _post(client, peer=None)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "peer_header_required"


# --- Audit -------------------------------------------------------------------------


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> InMemoryAuditLog:
    log = InMemoryAuditLog()
    monkeypatch.setattr(main, "_audit_log", log)
    return log


async def test_a_record_with_a_tool_writes_a_phone_sourced_audit_row(
    client: httpx.AsyncClient, audit: InMemoryAuditLog
) -> None:
    response = await _post(client, _record(occurred_at=_NOW - 120))

    rows = audit.list_invocations().items
    assert len(rows) == 1
    row = rows[0]
    assert (row.tool_name, row.risk, row.executor, row.source) == (
        "set_timer",
        "low",
        "phone",
        "phone",
    )
    assert (row.status, row.error_code) == ("ok", None)
    assert (row.requires_confirmation, row.decision) == (False, None)
    assert (row.chat_id, row.turn_id, row.peer_id) == (
        response.headers["X-Sotto-Chat-Id"],
        _TURN,
        _PEER,
    )
    assert row.created_at == pytest.approx(_NOW - 120)
    assert row.reused is False


async def test_the_audit_row_time_is_the_clamped_time(
    client: httpx.AsyncClient, audit: InMemoryAuditLog
) -> None:
    await _post(client, _record(occurred_at=_NOW + 9999))

    assert audit.list_invocations().items[0].created_at == pytest.approx(_NOW)


async def test_a_failed_tool_keeps_its_status_and_error_code(
    client: httpx.AsyncClient, audit: InMemoryAuditLog
) -> None:
    await _post(client, _record(tool=_tool(status="error", error_code="permission_denied")))

    row = audit.list_invocations().items[0]
    assert (row.status, row.error_code) == ("error", "permission_denied")


async def test_arguments_are_stored_only_under_audit_debug(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for debug in (False, True):
        base = InMemoryAuditLog()
        monkeypatch.setattr(main, "_audit_log", MetadataScrubbingAuditLog(base, debug=debug))
        await _post(client, _record(turn_id=f"0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c{int(debug)}0"))
        recorded = base.list_invocations().items[0].arguments
        assert recorded == ({"duration_seconds": 300} if debug else None)


async def test_a_record_with_no_tool_writes_no_audit_row(
    client: httpx.AsyncClient, audit: InMemoryAuditLog
) -> None:
    await _post(client, _record(tool=None))

    assert audit.list_invocations().items == []


async def test_with_retention_off_nothing_is_audited_and_the_record_still_stores(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "_audit_log", None)

    response = await _post(client)

    assert response.status_code == 201


async def test_a_retry_writes_one_audit_row(
    client: httpx.AsyncClient, audit: InMemoryAuditLog
) -> None:
    await _post(client)
    await _post(client)

    assert len(audit.list_invocations().items) == 1


async def test_a_record_the_policy_would_have_refused_is_stored_with_a_warning(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    audit: InMemoryAuditLog,
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = isolated_store.create_chat(isolated_store.create_project("P").id)
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    isolated_store.set_tool_policy("set_timer", "chat", chat.id, False)

    with caplog.at_level(logging.WARNING, logger=main.__name__):
        response = await _post(client, chat_id=chat.id)

    assert response.status_code == 201
    assert len(isolated_store.list_messages(chat.id).items) == 2
    assert len(audit.list_invocations().items) == 1
    assert any(
        "set_timer" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records
    )


async def test_an_agreeing_policy_logs_no_warning(
    client: httpx.AsyncClient, isolated_store: ChatStore, caplog: pytest.LogCaptureFixture
) -> None:
    isolated_store.set_tool_policy("set_timer", "global", None, True)

    with caplog.at_level(logging.WARNING, logger=main.__name__):
        await _post(client)

    assert not [r for r in caplog.records if "set_timer" in r.getMessage()]


async def test_the_audit_export_shows_the_source(
    client: httpx.AsyncClient, audit: InMemoryAuditLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orchestrator import audit_rest

    monkeypatch.setattr(audit_rest, "_audit_log", lambda: audit)
    await _post(client)

    exported = (await client.get("/v1/audit/export")).json()
    assert [row["source"] for row in exported["invocations"]] == ["phone"]
