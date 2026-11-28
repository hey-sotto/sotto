# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The shared AuditLog contract suite (docs/specs/tools.md section 7).

One parametrized module encodes the audit-trail persistence guarantees once and
runs them against every backend: the in-memory ``InMemoryAuditLog``, the SQLite
``SqlAuditLog``, and, when ``SOTTO_TEST_PG_URL`` is set, the Postgres
``SqlAuditLog`` (the same class pointed at a Postgres URL). This mirrors the
``ChatStore`` contract suite so the audit tables get the same both-dialects gate
required by the tools spec.

The audit log is append-only: it records tool invocations and permission-grant
snapshots and lists them newest first. There is no update or delete path, so a
recorded entry is durable and immutable.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from orchestrator.audit import (
    AuditExport,
    AuditLog,
    InMemoryAuditLog,
    PermissionGrant,
    ToolInvocation,
)
from orchestrator.db import to_sync_url
from orchestrator.sql_audit import build_audit_log
from orchestrator.store import UNSET


@dataclass(slots=True)
class _Factory:
    """A reusable way to open a fresh or reopened audit log of one backend.

    Arguments:
        open: Callable returning an AuditLog pointed at the same target. Calling
            it twice against a durable backend reopens the same database.
        durable: Whether the backend persists across reopen.
    """

    open: Callable[[], AuditLog]
    durable: bool


def _reset_postgres(sync_url: str) -> None:
    """Drop any schema a prior test left so each test starts empty (CI only)."""
    from alembic import command

    from migration_helpers import make_alembic_config

    config = make_alembic_config(sync_url)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = sync_url
    try:
        command.downgrade(config, "base")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous


def _require_pg_url() -> str:
    """Return ``SOTTO_TEST_PG_URL`` or skip the test when it is unset."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres audit leg is CI-only")
    return pg_url


@pytest.fixture(params=["memory", "sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def factory(request: pytest.FixtureRequest, tmp_path) -> Iterator[_Factory]:
    """Yield a backend factory for the parametrized audit log under test."""
    if request.param == "memory":
        log = InMemoryAuditLog()
        yield _Factory(open=lambda: log, durable=False)
        return

    if request.param == "sqlite":
        db_url = f"sqlite+pysqlite:///{tmp_path / 'audit.db'}"
        yield _Factory(open=lambda: build_audit_log(db_url), durable=True)
        return

    pg_url = _require_pg_url()
    _reset_postgres(to_sync_url(pg_url))
    yield _Factory(open=lambda: build_audit_log(pg_url), durable=True)


@pytest.fixture
def log(factory: _Factory) -> AuditLog:
    """Open a fresh audit log from the parametrized factory."""
    return factory.open()


def _invocation(**overrides: object) -> ToolInvocation:
    """Build a representative high-risk, approved invocation record."""
    base = {
        "tool_name": "send_sms",
        "risk": "high",
        "executor": "phone",
        "status": "ok",
        "arguments": {"to": "+14155550123", "body": "running late"},
        "requires_confirmation": True,
        "decision": "approved",
        "chat_id": "chat-1",
        "turn_id": "turn-1",
        "invocation_id": "call_abc",
        "peer_id": "z-peer",
    }
    base.update(overrides)
    return ToolInvocation(**base)  # type: ignore[arg-type]


def test_record_invocation_assigns_id_and_timestamp(log: AuditLog) -> None:
    """Recording an invocation assigns an id and a timestamp and echoes fields."""
    stored = log.record_invocation(_invocation())
    assert stored.id
    assert stored.created_at > 0
    assert stored.tool_name == "send_sms"
    assert stored.arguments == {"to": "+14155550123", "body": "running late"}
    assert stored.requires_confirmation is True
    assert stored.decision == "approved"


def test_recorded_invocation_round_trips_in_listing(log: AuditLog) -> None:
    """A recorded invocation reads back field-for-field in the listing."""
    stored = log.record_invocation(_invocation())
    listed = log.list_invocations().items
    assert listed == [stored]


def test_invocations_listed_newest_first(log: AuditLog) -> None:
    """Invocations list newest first (created_at desc, id desc)."""
    first = log.record_invocation(_invocation(created_at=1.0, invocation_id="a"))
    second = log.record_invocation(_invocation(created_at=2.0, invocation_id="b"))
    third = log.record_invocation(_invocation(created_at=3.0, invocation_id="c"))
    ids = [r.id for r in log.list_invocations().items]
    assert ids == [third.id, second.id, first.id]


def test_list_invocations_filters_by_chat(log: AuditLog) -> None:
    """UNSET lists all invocations; a chat id scopes to that chat only."""
    a = log.record_invocation(_invocation(chat_id="chat-a", invocation_id="a"))
    b = log.record_invocation(_invocation(chat_id="chat-b", invocation_id="b"))

    all_ids = {r.id for r in log.list_invocations(UNSET).items}
    assert all_ids == {a.id, b.id}

    scoped = {r.id for r in log.list_invocations("chat-a").items}
    assert scoped == {a.id}


def test_list_invocations_filters_chatless(log: AuditLog) -> None:
    """None scopes the listing to invocations with no chat."""
    loose = log.record_invocation(_invocation(chat_id=None, invocation_id="loose"))
    log.record_invocation(_invocation(chat_id="chat-x", invocation_id="x"))
    chatless = {r.id for r in log.list_invocations(None).items}
    assert chatless == {loose.id}


def test_record_denied_invocation(log: AuditLog) -> None:
    """A denied high-risk call is auditable with its decision and status."""
    log.record_invocation(_invocation(status="denied", decision="denied", error_code="user_denied"))
    got = log.list_invocations().items[0]
    assert got.status == "denied"
    assert got.decision == "denied"
    assert got.error_code == "user_denied"


def test_recorded_invocation_is_immutable_to_caller_mutation(log: AuditLog) -> None:
    """Mutating the caller's arguments after record must not alter the stored row.

    The trail is append-only and immutable, so every backend snapshots the
    arguments on record rather than aliasing the caller's dict.
    """
    args = {"to": "+1", "body": "first"}
    log.record_invocation(_invocation(arguments=args))
    args["body"] = "tampered"
    got = log.list_invocations().items[0]
    assert got.arguments == {"to": "+1", "body": "first"}


def test_recorded_grant_is_immutable_to_caller_mutation(log: AuditLog) -> None:
    """Mutating the caller's granted list after record must not alter the row."""
    caps = ["sms"]
    log.record_grant(PermissionGrant(granted=caps))
    caps.append("calendar_read")
    got = log.list_grants().items[0]
    assert got.granted == ["sms"]


def test_record_grant_snapshot_round_trip(log: AuditLog) -> None:
    """A permission-grant snapshot records its capability list and shizuku flag."""
    stored = log.record_grant(
        PermissionGrant(granted=["sms", "calendar_read"], shizuku=True, peer_id="z-peer")
    )
    assert stored.id
    assert stored.created_at > 0
    listed = log.list_grants().items
    assert listed == [stored]
    assert listed[0].granted == ["sms", "calendar_read"]
    assert listed[0].shizuku is True


def test_grants_listed_newest_first(log: AuditLog) -> None:
    """Grant snapshots list newest first, tracking capability changes over time."""
    first = log.record_grant(PermissionGrant(granted=["sms"], created_at=1.0))
    second = log.record_grant(PermissionGrant(granted=["sms", "alarms"], created_at=2.0))
    ids = [g.id for g in log.list_grants().items]
    assert ids == [second.id, first.id]


def test_empty_listings(log: AuditLog) -> None:
    """Empty audit logs return an empty page, never an error."""
    assert log.list_invocations().items == []
    assert log.list_invocations().next_cursor is None
    assert log.list_grants().items == []


def test_invocation_pagination_no_duplicates_no_gaps(log: AuditLog) -> None:
    """Paging invocations reproduces the full newest-first list."""
    recorded = [
        log.record_invocation(_invocation(created_at=float(i), invocation_id=str(i)))
        for i in range(5)
    ]
    expected = [r.id for r in reversed(recorded)]

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = log.list_invocations(limit=2, cursor=cursor)
        seen.extend(r.id for r in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert seen == expected


def test_bad_cursor_raises_value_error(log: AuditLog) -> None:
    """A cursor that does not decode raises ValueError."""
    with pytest.raises(ValueError, match="invalid cursor"):
        log.list_invocations(cursor="not-a-real-cursor")


def test_metadata_only_null_arguments_round_trip(log: AuditLog) -> None:
    """A metadata-only record (arguments None) reads back as null, not an object.

    tools.md 7.4 keeps the default posture distinguishable from a debug record
    that happened to carry an empty argument object, so None must survive the
    round trip rather than collapsing to ``{}``.
    """
    stored = log.record_invocation(_invocation(arguments=None))
    assert stored.arguments is None
    got = log.list_invocations().items[0]
    assert got.arguments is None


def test_prune_expires_records_before_cutoff(log: AuditLog) -> None:
    """Prune drops every record older than the cutoff, across both kinds."""
    old_call = _invocation(created_at=10.0, invocation_id="old")
    new_call = _invocation(created_at=100.0, invocation_id="new")
    log.record_invocation(old_call)
    kept_call = log.record_invocation(new_call)
    log.record_grant(PermissionGrant(granted=["sms"], created_at=10.0))
    kept_grant = log.record_grant(PermissionGrant(granted=["alarms"], created_at=100.0))

    removed = log.prune(before=50.0)

    assert removed == 2
    assert [r.id for r in log.list_invocations().items] == [kept_call.id]
    assert [g.id for g in log.list_grants().items] == [kept_grant.id]


def test_prune_is_inclusive_of_the_cutoff_edge(log: AuditLog) -> None:
    """A record exactly at the cutoff is kept; only strictly-older rows expire."""
    log.record_invocation(_invocation(created_at=50.0, invocation_id="edge"))
    assert log.prune(before=50.0) == 0
    assert len(log.list_invocations().items) == 1


def test_clear_empties_the_whole_trail(log: AuditLog) -> None:
    """Clear is all-or-nothing over both record kinds and reports the count."""
    log.record_invocation(_invocation(invocation_id="a"))
    log.record_invocation(_invocation(invocation_id="b"))
    log.record_grant(PermissionGrant(granted=["sms"]))

    removed = log.clear()

    assert removed == 3
    assert log.list_invocations().items == []
    assert log.list_grants().items == []


def test_export_dumps_both_kinds_newest_first(log: AuditLog) -> None:
    """Export returns every invocation and grant, each newest first."""
    older = log.record_invocation(_invocation(created_at=1.0, invocation_id="older"))
    newer = log.record_invocation(_invocation(created_at=2.0, invocation_id="newer"))
    grant_older = log.record_grant(PermissionGrant(granted=["sms"], created_at=1.0))
    grant_newer = log.record_grant(PermissionGrant(granted=["alarms"], created_at=2.0))

    dump = log.export()

    assert isinstance(dump, AuditExport)
    assert [r.id for r in dump.invocations] == [newer.id, older.id]
    assert [g.id for g in dump.grants] == [grant_newer.id, grant_older.id]


def test_export_of_empty_trail(log: AuditLog) -> None:
    """Exporting an empty trail yields empty lists, never an error."""
    dump = log.export()
    assert dump.invocations == []
    assert dump.grants == []


def test_durability(factory: _Factory) -> None:
    """Reopening a durable backend reads back previously recorded audit rows."""
    if not factory.durable:
        pytest.skip("backend does not persist across reopen")

    log = factory.open()
    invocation = log.record_invocation(_invocation())
    grant = log.record_grant(PermissionGrant(granted=["sms"], shizuku=False))

    reopened = factory.open()
    assert reopened.list_invocations().items == [invocation]
    assert reopened.list_grants().items == [grant]


def test_reused_flag_round_trips_and_defaults_false(log: AuditLog) -> None:
    """An invocation whose result was reused on a retry keeps ``reused`` (api.md 7.7)."""
    ran = log.record_invocation(_invocation(invocation_id="call_ran"))
    reused = log.record_invocation(_invocation(invocation_id="call_reused", reused=True))

    assert ran.reused is False
    listed = {r.invocation_id: r for r in log.list_invocations(limit=10).items}
    assert listed["call_ran"].reused is False
    assert listed["call_reused"].reused is True
    exported = {r.invocation_id: r for r in log.export().invocations}
    assert exported["call_reused"].reused is True
    assert reused.reused is True


def test_source_round_trips_and_defaults_to_mac(log: AuditLog) -> None:
    """A phone-reported invocation says so; every other row is the orchestrator's (tools.md 7)."""
    log.record_invocation(_invocation(invocation_id="call_mac"))
    log.record_invocation(_invocation(invocation_id="call_phone", source="phone"))

    listed = {r.invocation_id: r for r in log.list_invocations(limit=10).items}
    assert listed["call_mac"].source == "mac"
    assert listed["call_phone"].source == "phone"
    exported = {r.invocation_id: r for r in log.export().invocations}
    assert exported["call_phone"].source == "phone"
