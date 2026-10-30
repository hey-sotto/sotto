# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Mirror synced ``tool_toggle`` records onto the Mac's ``tool_policy`` rows.

The change log (sync.md 7.4) is where the phone and the Mac agree on each tool
switch: it alone decides last-write-wins. A turn reads ``tool_policy``, so every
toggle the log accepts as the winner is projected onto that table here.
``tool:global:X`` maps to the global row and ``tool:<project id>:X`` to that
project's row; chat-scope rows never sync and are never touched.

The log and the chat store are separate engines, so the projection is not atomic
with the apply. Two startup passes keep them in step: :func:`backfill_tool_policy`
gives every existing global or project row that the log does not name a record
of its own, and :func:`reconcile_tool_policy` then rewrites the rows from the log,
which heals a crash between an apply and its projection.

A record the Mac cannot honor stays in the log and is skipped here, with a log
line: a tool the registry does not know, a project the Mac does not have, and a
phone tool switched on below global scope (``tool.invoke`` carries no project,
so a phone tool can only be on globally).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from orchestrator.store import ChatStore, ConfirmPolicy, ToolPolicy, ToolScope
from orchestrator.sync import GLOBAL_SCOPE, Change, tool_toggle_id
from orchestrator.sync_engine import SyncHub
from orchestrator.sync_store import SyncStore
from orchestrator.tools import is_phone_tool, is_registered_tool

_logger = logging.getLogger(__name__)

TOOL_TOGGLE = "tool_toggle"
"""The change-log entity this module projects."""

RECONCILE_PAGE = 500
"""How many log records one reconcile read pulls at a time."""


@dataclass(frozen=True, slots=True)
class _Target:
    """The ``tool_policy`` key one toggle record names."""

    tool_name: str
    scope: ToolScope
    scope_id: str | None


@dataclass(frozen=True, slots=True)
class _Row:
    """The row a toggle record says should exist (None in a plan means: no row)."""

    enabled: bool
    confirm: ConfirmPolicy | None
    updated_at: float


async def project_change(change: Change, store: ChatStore) -> None:
    """Project one change the log accepted as the winner onto ``tool_policy``.

    Changes to any other entity are ignored. The store calls run on a worker
    thread, since this runs as the sync hub's ``on_applied`` hook under its
    ordering lock and must not block the event loop.

    Arguments:
        change: A change the log accepted (a winner or a cascade tombstone).
        store: The canonical chat store holding ``tool_policy``.
    """
    if change.entity != TOOL_TOGGLE:
        return
    await asyncio.to_thread(_project, change, store)


def reconcile_tool_policy(sync_store: SyncStore, store: ChatStore) -> int:
    """Rewrite the global and project ``tool_policy`` rows from the change log.

    Every ``tool_toggle`` record in the log is projected again: an upsert sets its
    row and a tombstone removes it. A row already equal to its record is left
    alone, so a second pass writes nothing. Rows the log does not name are left
    alone too (the backfill gives each a record first), and chat rows are never
    touched. Blocking: run it on a worker thread, and only while the store is
    unlocked, since reading the log decrypts each record's payload.

    Arguments:
        sync_store: The canonical change log.
        store: The canonical chat store holding ``tool_policy``.

    Returns:
        How many rows were written or removed.
    """
    written = 0
    since = 0
    while page := sync_store.changes_since(since, RECONCILE_PAGE):
        for change in page:
            if change.entity == TOOL_TOGGLE and _project(change, store):
                written += 1
        since = page[-1].seq or since
    return written


async def backfill_tool_policy(hub: SyncHub, store: ChatStore, *, mac_device_id: str) -> int:
    """Publish every global or project ``tool_policy`` row the log does not name.

    Run once at startup before :func:`reconcile_tool_policy`, so rows written
    before the log existed (the mini's switches from the mac-app) are neither
    lost to the reconcile nor hidden from the phone. Each row is published as a
    ``tool_toggle`` upsert stamped with the row's own time in milliseconds and the
    Mac's device id. A row that already has a log record, tombstone included, is
    skipped, so a second run publishes nothing.

    Arguments:
        hub: The sync hub; each record goes through :meth:`SyncHub.publish`, so it
            fans out to open sessions and runs the projection hook.
        store: The canonical chat store holding ``tool_policy``.
        mac_device_id: The Mac's own device id, stamped as ``updated_by``.

    Returns:
        How many records the log accepted.
    """
    rows = await asyncio.to_thread(store.list_tool_policies)
    published = 0
    for row in rows:
        change = _backfill_change(row, mac_device_id)
        if change is None:
            continue
        if await asyncio.to_thread(hub.store.get, change.id) is not None:
            continue
        outcome = await hub.publish(change)
        if outcome.status == "applied":
            published += 1
        else:
            _logger.warning(
                "tool policy backfill: the log did not accept %s (%s)", change.id, outcome.status
            )
    return published


def _backfill_change(row: ToolPolicy, mac_device_id: str) -> Change | None:
    """Build the ``tool_toggle`` record for one row, or None if it does not sync."""
    if row.scope not in ("global", "project"):
        return None  # Chat-scope rows are Mac-only and never sync.
    if not is_registered_tool(row.tool_name):
        _logger.warning(
            "tool policy backfill: %s is not a registered tool; not publishing it", row.tool_name
        )
        return None
    if row.scope == "project" and row.enabled and is_phone_tool(row.tool_name):
        _logger.warning(
            "tool policy backfill: phone tool %s is on for project %s, which a phone tool "
            "cannot be; not publishing it",
            row.tool_name,
            row.scope_id,
        )
        return None
    scope = GLOBAL_SCOPE if row.scope == "global" else str(row.scope_id)
    return Change(
        entity=TOOL_TOGGLE,
        id=tool_toggle_id(scope, row.tool_name),
        op="upsert",
        updated_at=round(row.updated_at * 1000),
        updated_by=mac_device_id,
        fields={
            "tool_id": row.tool_name,
            "scope": scope,
            "enabled": row.enabled,
            "confirm": row.confirm or "default",
        },
    )


def _project(change: Change, store: ChatStore) -> bool:
    """Make the row one toggle record names match it; return whether it was written."""
    plan = _plan(change, store)
    if plan is None:
        return False
    target, row = plan
    if row is None:
        return store.delete_tool_policy(target.tool_name, target.scope, target.scope_id)
    current = store.get_tool_policy(target.tool_name, target.scope, target.scope_id)
    if (
        current is not None
        and current.enabled == row.enabled
        and current.confirm == row.confirm
        and current.updated_at == row.updated_at
    ):
        return False
    store.set_tool_policy(
        target.tool_name,
        target.scope,
        target.scope_id,
        row.enabled,
        row.confirm,
        updated_at=row.updated_at,
    )
    return True


def _plan(change: Change, store: ChatStore) -> tuple[_Target, _Row | None] | None:
    """Decide which row a toggle record names and what it should hold.

    Returns None when the record must not be projected (logged).
    """
    parts = change.id.split(":", 2)
    if len(parts) != 3 or parts[0] != "tool":
        _logger.warning("tool projection: %r is not a tool_toggle id; skipping it", change.id)
        return None
    _, scope, tool_name = parts
    if not is_registered_tool(tool_name):
        _logger.warning(
            "tool projection: %s is not a registered tool; keeping %s in the log only",
            tool_name,
            change.id,
        )
        return None
    if scope == GLOBAL_SCOPE:
        target = _Target(tool_name=tool_name, scope="global", scope_id=None)
    else:
        if store.get_project(scope) is None:
            # A tombstone for a project the Mac already deleted is the normal end
            # of a project delete (its rows went with it), so only an upsert warns.
            log = _logger.debug if change.is_delete else _logger.warning
            log(
                "tool projection: project %s is not on this Mac; keeping %s in the log only",
                scope,
                change.id,
            )
            return None
        target = _Target(tool_name=tool_name, scope="project", scope_id=scope)
    if change.is_delete:
        return target, None
    fields = change.fields or {}
    enabled = bool(fields.get("enabled"))
    if target.scope == "project" and enabled and is_phone_tool(tool_name):
        _logger.warning(
            "tool projection: phone tool %s cannot be on for project %s; "
            "keeping %s in the log only",
            tool_name,
            scope,
            change.id,
        )
        return None
    confirm = fields.get("confirm", "default")
    return target, _Row(
        enabled=enabled,
        confirm=None if confirm == "default" else confirm,
        updated_at=change.updated_at / 1000,
    )
