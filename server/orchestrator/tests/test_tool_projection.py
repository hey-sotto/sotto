# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Projecting synced ``tool_toggle`` records onto ``tool_policy`` (sync.md 7.4).

The change log decides last-write-wins; the projection only mirrors what it
accepted onto the Mac's canonical ``tool_policy`` rows, which the turn reads.
Every test runs against both store pairs: in-memory, and SQLite for the chat
store and the change log alike.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore, InMemoryChatStore
from orchestrator.sync import Change, new_uuid7, tool_toggle_id
from orchestrator.sync_engine import SyncHub
from orchestrator.sync_store import InMemorySyncStore, SyncStore, build_sync_store
from orchestrator.tool_projection import (
    backfill_tool_policy,
    project_change,
    reconcile_tool_policy,
)
from orchestrator.tools import TOOL_REGISTRY

MAC = "bb" * 32
PHONE = "aa" * 32
JULY_30 = 1_785_412_800.0
"""2026-07-30 00:00 UTC, the day the owner switched the mini's tools on."""


@dataclass
class Stores:
    """One chat store and one change log, from the same backend family."""

    chat: ChatStore
    log: SyncStore


@pytest.fixture(params=["memory", "sqlite"])
def stores(request: pytest.FixtureRequest, tmp_path) -> Iterator[Stores]:
    """Yield a fresh chat store and change log for the parametrized backend."""
    if request.param == "memory":
        yield Stores(chat=InMemoryChatStore(), log=InMemorySyncStore())
        return
    chat = build_store(f"sqlite+pysqlite:///{tmp_path / 'chat.db'}")
    log = build_sync_store(f"sqlite+pysqlite:///{tmp_path / 'sync.db'}")
    yield Stores(chat=chat, log=log)
    log.close()


def _toggle(
    scope: str,
    tool_id: str,
    *,
    enabled: bool = True,
    confirm: str = "default",
    updated_at: int = 1_790_000_000_123,
    updated_by: str = PHONE,
) -> Change:
    """A ``tool_toggle`` upsert as the phone pushes it."""
    return Change(
        entity="tool_toggle",
        id=tool_toggle_id(scope, tool_id),
        op="upsert",
        updated_at=updated_at,
        updated_by=updated_by,
        fields={"tool_id": tool_id, "scope": scope, "enabled": enabled, "confirm": confirm},
    )


def _tombstone(scope: str, tool_id: str, *, updated_at: int = 1_790_000_100_000) -> Change:
    """A ``tool_toggle`` delete (inherit)."""
    return Change(
        entity="tool_toggle",
        id=tool_toggle_id(scope, tool_id),
        op="delete",
        updated_at=updated_at,
        updated_by=PHONE,
    )


async def test_global_upsert_projects_row(stores: Stores) -> None:
    """A global toggle lands on the global row; `default` is stored as null, ms as s."""
    await project_change(_toggle("global", "web_search", updated_at=1_790_000_000_123), stores.chat)

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert row.enabled is True
    assert row.confirm is None
    assert row.updated_at == pytest.approx(1_790_000_000.123)


async def test_project_upsert_projects_row(stores: Stores) -> None:
    """A project toggle lands on that project's row, carrying its confirm override."""
    project = stores.chat.create_project("Home")

    await project_change(
        _toggle(project.id, "web_search", enabled=False, confirm="always"), stores.chat
    )

    row = stores.chat.get_tool_policy("web_search", "project", project.id)
    assert row is not None
    assert row.enabled is False
    assert row.confirm == "always"
    assert stores.chat.get_tool_policy("web_search", "global", None) is None


async def test_delete_removes_row(stores: Stores) -> None:
    """A tombstone removes the row, so the scope inherits again."""
    stores.chat.set_tool_policy("web_search", "global", None, True)
    project = stores.chat.create_project("Home")
    stores.chat.set_tool_policy("web_search", "project", project.id, False)

    await project_change(_tombstone("global", "web_search"), stores.chat)
    await project_change(_tombstone(project.id, "web_search"), stores.chat)

    assert stores.chat.get_tool_policy("web_search", "global", None) is None
    assert stores.chat.get_tool_policy("web_search", "project", project.id) is None


async def test_unknown_tool_is_not_projected_and_logged(
    stores: Stores, caplog: pytest.LogCaptureFixture
) -> None:
    """A tool the registry does not know stays in the log only, and says so."""
    with caplog.at_level(logging.WARNING, logger="orchestrator.tool_projection"):
        await project_change(_toggle("global", "teleport"), stores.chat)

    assert stores.chat.list_tool_policies() == []
    assert any("teleport" in record.getMessage() for record in caplog.records)


async def test_missing_project_is_skipped(stores: Stores, caplog: pytest.LogCaptureFixture) -> None:
    """A toggle for a project the Mac does not have is not projected."""
    missing = new_uuid7()

    with caplog.at_level(logging.WARNING, logger="orchestrator.tool_projection"):
        await project_change(_toggle(missing, "web_search"), stores.chat)

    assert stores.chat.list_tool_policies() == []
    assert any(missing in record.getMessage() for record in caplog.records)


async def test_a_phone_tool_switched_on_below_global_is_skipped(
    stores: Stores, caplog: pytest.LogCaptureFixture
) -> None:
    """A phone tool can only be on at global scope, so a project "on" is not stored."""
    project = stores.chat.create_project("Home")

    with caplog.at_level(logging.WARNING, logger="orchestrator.tool_projection"):
        await project_change(_toggle(project.id, "send_sms", enabled=True), stores.chat)
        await project_change(_toggle(project.id, "get_battery", enabled=False), stores.chat)

    assert stores.chat.get_tool_policy("send_sms", "project", project.id) is None
    off = stores.chat.get_tool_policy("get_battery", "project", project.id)
    assert off is not None
    assert off.enabled is False
    assert any("send_sms" in record.getMessage() for record in caplog.records)


async def test_other_entities_are_ignored(stores: Stores) -> None:
    """Only `tool_toggle` records touch tool policy."""
    project = Change(
        entity="project",
        id=new_uuid7(),
        op="upsert",
        updated_at=1,
        updated_by=PHONE,
        fields={"name": "Home", "created_at": 1},
    )

    await project_change(project, stores.chat)

    assert stores.chat.list_tool_policies() == []


def test_reconcile_rewrites_from_log_and_spares_chat_rows(stores: Stores) -> None:
    """The log wins over every global and project row it names; chat rows are Mac-only."""
    project = stores.chat.create_project("Home")
    chat = stores.chat.create_chat(project_id=project.id)
    # The store drifted from the log (a crash between apply and projection).
    stores.chat.set_tool_policy("web_search", "global", None, False, updated_at=10.0)
    stores.chat.set_tool_policy("get_battery", "global", None, True, updated_at=10.0)
    stores.chat.set_tool_policy("web_search", "chat", chat.id, False, updated_at=10.0)
    # A row the log does not name is left alone (the backfill gives it a record).
    stores.chat.set_tool_policy("set_timer", "global", None, True, updated_at=10.0)
    stores.log.apply_change(_toggle("global", "web_search", enabled=True, confirm="never"))
    stores.log.apply_change(_toggle("global", "get_battery"))
    stores.log.apply_change(_tombstone("global", "get_battery"))
    stores.log.apply_change(_toggle(project.id, "web_search", enabled=False))
    stores.log.apply_change(_toggle("global", "teleport"))

    written = reconcile_tool_policy(stores.log, stores.chat)

    assert written == 3
    web = stores.chat.get_tool_policy("web_search", "global", None)
    assert web is not None
    assert (web.enabled, web.confirm) == (True, "never")
    assert web.updated_at == pytest.approx(1_790_000_000.123)
    assert stores.chat.get_tool_policy("get_battery", "global", None) is None
    scoped = stores.chat.get_tool_policy("web_search", "project", project.id)
    assert scoped is not None
    assert scoped.enabled is False
    chat_row = stores.chat.get_tool_policy("web_search", "chat", chat.id)
    assert chat_row is not None
    assert (chat_row.enabled, chat_row.updated_at) == (False, 10.0)
    assert stores.chat.get_tool_policy("set_timer", "global", None) is not None
    assert stores.chat.get_tool_policy("teleport", "global", None) is None
    # Idempotent: a second pass finds nothing to write.
    assert reconcile_tool_policy(stores.log, stores.chat) == 0


async def test_backfill_publishes_rows_without_log_records_once(stores: Stores) -> None:
    """Every global and project row with no log record is published, once."""
    hub = SyncHub(stores.log)
    project = stores.chat.create_project("Home")
    chat = stores.chat.create_chat(project_id=project.id)
    stores.chat.set_tool_policy("web_search", "global", None, True, "always", updated_at=12.5)
    stores.chat.set_tool_policy("get_battery", "project", project.id, False, updated_at=13.0)
    stores.chat.set_tool_policy("set_timer", "chat", chat.id, True, updated_at=14.0)
    # A row the log already names is not republished, whatever it holds.
    stores.chat.set_tool_policy("set_alarm", "global", None, True, updated_at=15.0)
    stores.log.apply_change(_toggle("global", "set_alarm", enabled=False))

    published = await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC)

    assert published == 2
    web = stores.log.get(tool_toggle_id("global", "web_search"))
    assert web is not None
    assert web.op == "upsert"
    assert (web.updated_at, web.updated_by) == (12_500, MAC)
    assert web.fields == {
        "tool_id": "web_search",
        "scope": "global",
        "enabled": True,
        "confirm": "always",
    }
    battery = stores.log.get(tool_toggle_id(project.id, "get_battery"))
    assert battery is not None
    assert battery.updated_at == 13_000
    assert battery.fields is not None
    assert (battery.fields["enabled"], battery.fields["confirm"]) == (False, "default")
    assert stores.log.get(tool_toggle_id(chat.id, "set_timer")) is None
    alarm = stores.log.get(tool_toggle_id("global", "set_alarm"))
    assert alarm is not None
    assert alarm.fields is not None
    assert alarm.fields["enabled"] is False

    assert await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC) == 0
    assert stores.log.head() == 3


async def test_backfill_keeps_the_15_july_rows_on(stores: Stores) -> None:
    """The mini's 15 global rows, all on, enter the log on and stay on (the union)."""
    names = [tool.name for tool in TOOL_REGISTRY][:15]
    for name in names:
        stores.chat.set_tool_policy(name, "global", None, True, None, updated_at=JULY_30)
    hub = SyncHub(stores.log, on_applied=lambda change: project_change(change, stores.chat))

    assert await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC) == 15
    reconcile_tool_policy(stores.log, stores.chat)

    records = [stores.log.get(tool_toggle_id("global", name)) for name in names]
    assert all(record is not None for record in records)
    assert [r.fields for r in records if r is not None] == [
        {"tool_id": name, "scope": "global", "enabled": True, "confirm": "default"}
        for name in names
    ]
    assert all(r.updated_at == int(JULY_30 * 1000) for r in records if r is not None)
    rows = stores.chat.list_tool_policies()
    assert len(rows) == 15
    assert all(row.enabled and row.confirm is None for row in rows)
