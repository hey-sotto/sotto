# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Projecting synced ``tool_toggle`` records onto ``tool_policy`` (sync.md 7.4).

The change log decides last-write-wins; the projection only mirrors what it
accepted onto the Mac's canonical ``tool_policy`` rows, which the turn reads.
Every test runs against both store pairs: in-memory, and SQLite for the chat
store and the change log alike.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

import pytest

from orchestrator import tool_projection
from orchestrator.lazy import Lazy
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore, InMemoryChatStore
from orchestrator.sync import Change, new_uuid7, tool_toggle_id
from orchestrator.sync_engine import SyncHub
from orchestrator.sync_store import InMemorySyncStore, SyncStore, build_sync_store
from orchestrator.tool_projection import (
    backfill_tool_policy,
    project_change,
    publish_tool_toggle,
    reconcile_tool_policy,
)

MAC = "bb" * 32
PHONE = "aa" * 32
JULY_30 = 1_785_412_800.0
"""2026-07-30 12:00 UTC, the day the owner switched the mini's tools on."""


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
    chat.close()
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
    await project_change(
        _toggle("global", "web_search", updated_at=1_790_000_000_123),
        stores.chat,
        mac_device_id=MAC,
    )

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert row.enabled is True
    assert row.confirm is None
    assert row.updated_at == pytest.approx(1_790_000_000.123)


async def test_project_upsert_projects_row(stores: Stores) -> None:
    """A project toggle lands on that project's row, carrying its confirm override."""
    project = stores.chat.create_project("Home")

    await project_change(
        _toggle(project.id, "web_search", enabled=False, confirm="always"),
        stores.chat,
        mac_device_id=MAC,
    )

    row = stores.chat.get_tool_policy("web_search", "project", project.id)
    assert row is not None
    assert row.enabled is False
    assert row.confirm == "always"
    assert stores.chat.get_tool_policy("web_search", "global", None) is None


async def test_delete_removes_row(stores: Stores) -> None:
    """A tombstone removes the row, so the scope inherits again."""
    stores.chat.set_tool_policy("web_search", "global", None, True, updated_at=10.0)
    project = stores.chat.create_project("Home")
    stores.chat.set_tool_policy("web_search", "project", project.id, False, updated_at=10.0)

    await project_change(_tombstone("global", "web_search"), stores.chat, mac_device_id=MAC)
    await project_change(_tombstone(project.id, "web_search"), stores.chat, mac_device_id=MAC)

    assert stores.chat.get_tool_policy("web_search", "global", None) is None
    assert stores.chat.get_tool_policy("web_search", "project", project.id) is None


async def test_unknown_tool_is_not_projected_and_logged(
    stores: Stores, caplog: pytest.LogCaptureFixture
) -> None:
    """A tool the registry does not know stays in the log only, and says so."""
    with caplog.at_level(logging.WARNING, logger="orchestrator.tool_projection"):
        await project_change(_toggle("global", "teleport"), stores.chat, mac_device_id=MAC)

    assert stores.chat.list_tool_policies() == []
    assert any("teleport" in record.getMessage() for record in caplog.records)


async def test_missing_project_is_skipped(stores: Stores, caplog: pytest.LogCaptureFixture) -> None:
    """A toggle for a project the Mac does not have is not projected."""
    missing = new_uuid7()

    with caplog.at_level(logging.WARNING, logger="orchestrator.tool_projection"):
        await project_change(_toggle(missing, "web_search"), stores.chat, mac_device_id=MAC)

    assert stores.chat.list_tool_policies() == []
    assert any(missing in record.getMessage() for record in caplog.records)


async def test_a_phone_tool_switched_on_below_global_is_skipped(
    stores: Stores, caplog: pytest.LogCaptureFixture
) -> None:
    """A phone tool can only be on at global scope, so a project "on" is not stored."""
    project = stores.chat.create_project("Home")

    with caplog.at_level(logging.DEBUG, logger="orchestrator.tool_projection"):
        await project_change(
            _toggle(project.id, "send_sms", enabled=True), stores.chat, mac_device_id=MAC
        )
        await project_change(
            _toggle(project.id, "get_battery", enabled=False), stores.chat, mac_device_id=MAC
        )

    assert stores.chat.get_tool_policy("send_sms", "project", project.id) is None
    off = stores.chat.get_tool_policy("get_battery", "project", project.id)
    assert off is not None
    assert off.enabled is False
    assert any("send_sms" in record.getMessage() for record in caplog.records)


async def test_a_phone_tool_on_below_global_clears_the_project_row(stores: Stores) -> None:
    """Skipping the "on" also drops the old project row, so the scope inherits global.

    Otherwise the Mac would keep a stale project row while the phone's mirror holds
    the "on" record, and the two would disagree about that key.
    """
    project = stores.chat.create_project("Home")
    stores.chat.set_tool_policy("send_sms", "project", project.id, False, updated_at=10.0)

    await project_change(
        _toggle(project.id, "send_sms", enabled=True), stores.chat, mac_device_id=MAC
    )

    assert stores.chat.get_tool_policy("send_sms", "project", project.id) is None


@pytest.mark.parametrize("lower", ["default", "never"])
async def test_a_phone_record_cannot_lower_a_confirm_escalation(
    stores: Stores, caplog: pytest.LogCaptureFixture, lower: str
) -> None:
    """A phone-authored toggle keeps an "always" confirm; the rest of it still applies."""
    stores.chat.set_tool_policy("web_search", "global", None, True, "always", updated_at=10.0)

    with caplog.at_level(logging.INFO, logger="orchestrator.tool_projection"):
        await project_change(
            _toggle("global", "web_search", enabled=False, confirm=lower),
            stores.chat,
            mac_device_id=MAC,
        )

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert (row.enabled, row.confirm) == (False, "always")
    assert any("always" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("existing", [None, "default"])
async def test_a_phone_record_cannot_set_never_below_the_tier_default(
    stores: Stores, existing: str | None
) -> None:
    """`never` from a phone is a downgrade from the tier default, row or no row."""
    if existing is not None:
        stores.chat.set_tool_policy("web_search", "global", None, False, None, updated_at=10.0)

    await project_change(
        _toggle("global", "web_search", confirm="never"), stores.chat, mac_device_id=MAC
    )

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert (row.enabled, row.confirm) == (True, None)


async def test_a_phone_tombstone_cannot_drop_a_confirm_escalation(stores: Stores) -> None:
    """Removing an "always" row would lower its escalation too, so a phone cannot."""
    stores.chat.set_tool_policy("web_search", "global", None, True, "always", updated_at=10.0)

    await project_change(_tombstone("global", "web_search"), stores.chat, mac_device_id=MAC)

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert row.confirm == "always"


async def test_a_phone_record_may_raise_a_confirm_escalation(stores: Stores) -> None:
    """Raising the confirmation is always allowed, from either side."""
    stores.chat.set_tool_policy("web_search", "global", None, True, None, updated_at=10.0)

    await project_change(
        _toggle("global", "web_search", confirm="always"), stores.chat, mac_device_id=MAC
    )

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert row.confirm == "always"


@pytest.mark.parametrize("lower", ["default", "never"])
async def test_a_mac_record_may_lower_a_confirm_escalation(stores: Stores, lower: str) -> None:
    """Only a change the Mac authored may lower the confirmation."""
    stores.chat.set_tool_policy("web_search", "global", None, True, "always", updated_at=10.0)

    await project_change(
        _toggle("global", "web_search", confirm=lower, updated_by=MAC),
        stores.chat,
        mac_device_id=MAC,
    )

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert row.confirm == (None if lower == "default" else lower)


async def test_a_record_older_than_the_row_is_skipped(
    stores: Stores, caplog: pytest.LogCaptureFixture
) -> None:
    """A row written outside the log after the record is not clobbered by it."""
    stores.chat.set_tool_policy("web_search", "global", None, True, updated_at=1_795_000_000.0)

    with caplog.at_level(logging.WARNING, logger="orchestrator.tool_projection"):
        await project_change(
            _toggle("global", "web_search", enabled=False, updated_by=MAC),
            stores.chat,
            mac_device_id=MAC,
        )
        await project_change(_tombstone("global", "web_search"), stores.chat, mac_device_id=MAC)

    row = stores.chat.get_tool_policy("web_search", "global", None)
    assert row is not None
    assert (row.enabled, row.updated_at) == (True, 1_795_000_000.0)
    assert any("older" in record.getMessage() for record in caplog.records)


def test_a_repeated_reconcile_logs_nothing(
    stores: Stores, caplog: pytest.LogCaptureFixture
) -> None:
    """Routine phone toggles of guarded rows are logged once, when something changed."""
    project = stores.chat.create_project("Home")
    stores.chat.set_tool_policy("web_search", "global", None, True, "always", updated_at=10.0)
    stores.chat.set_tool_policy("get_battery", "global", None, True, "always", updated_at=10.0)
    stores.chat.set_tool_policy("send_sms", "project", project.id, False, updated_at=10.0)
    stores.log.apply_change(_toggle("global", "web_search", enabled=False))
    stores.log.apply_change(_toggle("global", "get_battery"))
    stores.log.apply_change(_tombstone("global", "get_battery"))
    stores.log.apply_change(_toggle(project.id, "send_sms", enabled=True))

    with caplog.at_level(logging.INFO, logger="orchestrator.tool_projection"):
        assert reconcile_tool_policy(stores.log, stores.chat, mac_device_id=MAC) == 3
    first = [r.getMessage() for r in caplog.records]
    assert any("web_search" in m for m in first)
    assert any("get_battery" in m for m in first)
    assert all(r.levelname == "INFO" for r in caplog.records)
    caplog.clear()

    with caplog.at_level(logging.INFO, logger="orchestrator.tool_projection"):
        assert reconcile_tool_policy(stores.log, stores.chat, mac_device_id=MAC) == 0

    assert caplog.records == []
    web = stores.chat.get_tool_policy("web_search", "global", None)
    battery = stores.chat.get_tool_policy("get_battery", "global", None)
    assert web is not None and (web.enabled, web.confirm) == (False, "always")
    assert battery is not None and battery.confirm == "always"
    assert stores.chat.get_tool_policy("send_sms", "project", project.id) is None


@pytest.mark.parametrize("pass_name", ["backfill", "reconcile"])
async def test_startup_removes_project_rows_that_switch_a_phone_tool_on(
    stores: Stores, caplog: pytest.LogCaptureFixture, pass_name: str
) -> None:
    """A phone tool on below global is no longer a valid row, so startup removes it."""
    project = stores.chat.create_project("Home")
    stores.chat.set_tool_policy("send_sms", "project", project.id, True, updated_at=10.0)
    stores.chat.set_tool_policy("get_battery", "project", project.id, False, updated_at=10.0)
    stores.chat.set_tool_policy("web_search", "project", project.id, True, updated_at=10.0)

    with caplog.at_level(logging.INFO, logger="orchestrator.tool_projection"):
        if pass_name == "backfill":
            await backfill_tool_policy(SyncHub(stores.log), stores.chat, mac_device_id=MAC)
        else:
            reconcile_tool_policy(stores.log, stores.chat, mac_device_id=MAC)

    assert stores.chat.get_tool_policy("send_sms", "project", project.id) is None
    assert stores.chat.get_tool_policy("get_battery", "project", project.id) is not None
    assert stores.chat.get_tool_policy("web_search", "project", project.id) is not None
    infos = [r for r in caplog.records if r.levelname == "INFO"]
    assert len(infos) == 1
    assert "send_sms" in infos[0].getMessage()
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


class _EntitySpyLog(InMemorySyncStore):
    """A change log that records the entity filter of every read."""

    def __init__(self) -> None:
        """Start with no reads recorded."""
        super().__init__()
        self.filters: list[str | None] = []

    def changes_since(
        self, since: int, limit: int = 500, *, entity: str | None = None
    ) -> list[Change]:
        """Record the filter, then read as usual."""
        self.filters.append(entity)
        return super().changes_since(since, limit, entity=entity)


def test_reconcile_reads_only_tool_toggle_records() -> None:
    """Reconcile asks the log for toggles only, so no other payload is decrypted."""
    log = _EntitySpyLog()
    log.apply_change(_toggle("global", "web_search"))
    chat = InMemoryChatStore()

    reconcile_tool_policy(log, chat, mac_device_id=MAC)

    assert log.filters
    assert set(log.filters) == {"tool_toggle"}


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

    await project_change(project, stores.chat, mac_device_id=MAC)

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
    stores.log.apply_change(
        _toggle("global", "web_search", enabled=True, confirm="never", updated_by=MAC)
    )
    stores.log.apply_change(_toggle("global", "get_battery"))
    stores.log.apply_change(_tombstone("global", "get_battery"))
    stores.log.apply_change(_toggle(project.id, "web_search", enabled=False))
    stores.log.apply_change(_toggle("global", "teleport"))

    written = reconcile_tool_policy(stores.log, stores.chat, mac_device_id=MAC)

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
    assert reconcile_tool_policy(stores.log, stores.chat, mac_device_id=MAC) == 0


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


async def test_backfill_warns_once_per_unregistered_tool(
    stores: Stores, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row naming an unknown tool warns once per process, then only at debug."""
    monkeypatch.setattr(tool_projection, "_warned_unregistered", set())
    hub = SyncHub(stores.log)
    stores.chat.set_tool_policy("teleport", "global", None, True, updated_at=10.0)

    with caplog.at_level(logging.DEBUG, logger="orchestrator.tool_projection"):
        # Startup, then two unlocks: the row stays, so every pass meets it.
        for _ in range(3):
            assert await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC) == 0
        stores.chat.set_tool_policy("hologram", "global", None, True, updated_at=11.0)
        await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC)

    def named(tool: str, level: int) -> int:
        return sum(
            1
            for record in caplog.records
            if tool in record.getMessage() and record.levelno == level
        )

    assert named("teleport", logging.WARNING) == 1
    assert named("teleport", logging.DEBUG) == 3
    # Another unknown tool gets its own warning.
    assert named("hologram", logging.WARNING) == 1


async def test_backfill_publishes_a_row_newer_than_its_log_record(stores: Stores) -> None:
    """A row written outside the log after its record is published, so the log catches up."""
    hub = SyncHub(stores.log)
    stores.log.apply_change(_toggle("global", "web_search", enabled=False))
    stores.chat.set_tool_policy("web_search", "global", None, True, updated_at=1_795_000_000.0)

    assert await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC) == 1

    record = stores.log.get(tool_toggle_id("global", "web_search"))
    assert record is not None
    assert (record.updated_at, record.updated_by) == (1_795_000_000_000, MAC)
    assert record.fields is not None
    assert record.fields["enabled"] is True
    assert await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC) == 0


async def test_backfill_keeps_the_15_july_rows_on(stores: Stores) -> None:
    """The mini's 15 global rows, all on, enter the log on and stay on (the union)."""
    names = [
        "web_search",
        "get_battery",
        "write_clipboard",
        "read_clipboard",
        "share_content",
        "start_navigation",
        "open_app",
        "calendar_read",
        "calendar_write",
        "set_alarm",
        "set_timer",
        "read_notifications",
        "send_sms",
        "place_call",
        "media_control",
    ]
    for name in names:
        stores.chat.set_tool_policy(name, "global", None, True, None, updated_at=JULY_30)
    hub = SyncHub(
        stores.log, on_applied=lambda change: project_change(change, stores.chat, mac_device_id=MAC)
    )

    assert await backfill_tool_policy(hub, stores.chat, mac_device_id=MAC) == 15
    reconcile_tool_policy(stores.log, stores.chat, mac_device_id=MAC)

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


async def _publish_global_timer(hub: SyncHub, chat: ChatStore) -> object:
    return await publish_tool_toggle(
        hub,
        chat,
        tool_name="set_timer",
        scope="global",
        scope_id=None,
        enabled=True,
        confirm=None,
        mac_device_id=MAC,
        updated_at_ms=None,
    )


async def test_publish_tool_toggle_refuses_while_the_caller_holds_the_ordering_lock() -> None:
    """A publish under the hub's lock raises at once instead of hanging on it.

    The publish runs in a spawned task, which the hub's own current-task guard
    cannot see, so the refusal has to happen before the spawn.
    """
    chat, log = InMemoryChatStore(), InMemorySyncStore()
    hub = SyncHub(log)

    async with hub.ordering():
        with pytest.raises(RuntimeError, match="already holds the SyncHub ordering lock"):
            await asyncio.wait_for(_publish_global_timer(hub, chat), 1.0)

    assert log.get(tool_toggle_id("global", "set_timer")) is None
    await hub.aclose()


async def test_publish_tool_toggle_refuses_from_an_on_applied_hook() -> None:
    """A hook that publishes a toggle gets the hub's RuntimeError, not a deadlock."""
    chat, log = InMemoryChatStore(), InMemorySyncStore()
    raised: list[BaseException] = []

    async def hook(change: Change) -> None:
        if change.id != tool_toggle_id("global", "read_clipboard"):
            return  # Only the first publish tries; a nested one must not recurse.
        try:
            await asyncio.wait_for(_publish_global_timer(hub, chat), 1.0)
        except BaseException as exc:  # The test records whatever escaped.
            raised.append(exc)

    hub = SyncHub(log, on_applied=hook)
    await asyncio.wait_for(hub.publish(_toggle("global", "read_clipboard")), 2.0)
    await hub.aclose()

    assert len(raised) == 1
    assert isinstance(raised[0], RuntimeError)
    assert "already holds the SyncHub ordering lock" in str(raised[0])


async def test_backfill_works_over_a_lazy_wrapped_change_log(stores: Stores) -> None:
    """The hub's store is a ``Lazy`` holder in the service; ``get(id)`` must reach it."""
    lazy_log = cast("SyncStore", Lazy(lambda: stores.log))
    stores.chat.set_tool_policy("web_search", "global", None, True, "always", updated_at=12.5)

    published = await backfill_tool_policy(SyncHub(lazy_log), stores.chat, mac_device_id=MAC)

    assert published == 1
    assert await backfill_tool_policy(SyncHub(lazy_log), stores.chat, mac_device_id=MAC) == 0
