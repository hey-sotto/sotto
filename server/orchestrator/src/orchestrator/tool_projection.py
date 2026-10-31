# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Mirror synced ``tool_toggle`` records onto the Mac's ``tool_policy`` rows.

The change log (sync.md 7.4) is where the phone and the Mac agree on each tool
switch: it decides last-write-wins. A turn reads ``tool_policy``, so every
toggle the log accepts as the winner is projected onto that table here.
``tool:global:X`` maps to the global row and ``tool:<project id>:X`` to that
project's row; chat-scope rows never sync and are never touched.

The log and the chat store are separate engines, so the projection is not atomic
with the apply. Two startup passes keep them in step: :func:`backfill_tool_policy`
publishes every existing global or project row that the log does not name, or
names with an older record, and :func:`reconcile_tool_policy` then rewrites the
rows from the log, which heals a crash between an apply and its projection.

Four rules guard the rows:

- A record older than the row it names is skipped (logged): the row was written
  outside the log after it, and the backfill publishes such a row so the log
  catches up rather than the row being clobbered.
- A record from a phone (``updated_by`` is not the Mac's own device id) never
  lowers a row's confirmation (``always`` over the tier default over ``never``):
  an ``always`` row keeps ``always`` against a phone ``default`` or ``never``, a
  phone ``never`` over the tier default (or over no row) is stored as the tier
  default, and a phone tombstone does not remove an ``always`` row (the row only
  takes the tombstone's time, so the refusal is recorded once). The rest of the
  record (``enabled``) still applies. Only a Mac-authored change may lower the
  confirmation; raising it is always allowed. Authorship is the record's
  ``updated_by`` against the Mac's current endpoint id, so if that id ever
  changes, the Mac's older records read as phone-authored and can no longer lower
  a confirmation: the safe direction.
- A record naming a tool the registry does not know, or a project the Mac does
  not have, stays in the log and is not projected (logged).
- A phone tool switched on below global scope (``tool.invoke`` carries no
  project, so a phone tool can only be on globally) is not stored. Any existing
  row for that project and tool is removed instead, so the scope inherits global
  and the Mac's row cannot disagree with the phone's mirror about that key. Both
  startup passes also remove any such row already in the store (it can survive
  from the interim REST route or a migration), with one log line.

A guard that changes what is stored is logged at info when it writes; a record
whose guarded outcome the row already holds is silent, so a repeated reconcile
logs nothing.

The Mac's own global and project writes (``PUT /v1/tools/policy``, a project's
``tool_overrides``, a project delete) go through the log as well, via
:func:`publish_tool_toggle` and the helpers built on it, so the log stays the one
place last-write-wins is decided and the phone sees every Mac edit.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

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

KEEP_CONFIRM: Final = "keep"
"""Pass as ``confirm`` to carry the current confirmation onto a published toggle."""

type ConfirmChoice = ConfirmPolicy | None | Literal["keep"]
"""A published toggle's confirm: a policy, None for the tier default, or keep."""

_publish_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)
"""One lock per event loop serializing Mac-side toggle publishes (see :func:`_publish_lock`)."""


def _publish_lock() -> asyncio.Lock:
    """Return the running loop's lock for Mac-side toggle publishes.

    A publish reads the current record, stamps past it, and publishes. Two
    concurrent unstamped writes to one key would otherwise read the same record,
    compute the same stamp, and tie, and a tie loses, so the later write would be
    dropped. Keyed by loop because an :class:`asyncio.Lock` binds to the first loop
    it waits on.
    """
    loop = asyncio.get_running_loop()
    lock = _publish_locks.get(loop)
    if lock is None:
        lock = _publish_locks[loop] = asyncio.Lock()
    return lock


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


_warned_unregistered: set[str] = set()
"""Tool names the backfill has already warned about; later passes log at debug.

Nothing removes a row that names an unregistered tool, so without this every
start and every unlock would warn about it again.
"""

_CONFIRM_RANK: dict[str | None, int] = {"never": 0, None: 1, "always": 2}
"""How strongly each stored confirm value asks for confirmation (None is the tier default)."""


async def project_change(change: Change, store: ChatStore, *, mac_device_id: str) -> None:
    """Project one change the log accepted as the winner onto ``tool_policy``.

    Changes to any other entity are ignored. The store calls run on a worker
    thread, since this runs as the sync hub's ``on_applied`` hook under its
    ordering lock and must not block the event loop.

    Arguments:
        change: A change the log accepted (a winner or a cascade tombstone).
        store: The canonical chat store holding ``tool_policy``.
        mac_device_id: The Mac's own device id; a change stamped with any other
            ``updated_by`` came from a phone and may not lower a confirmation.
    """
    if change.entity != TOOL_TOGGLE:
        return
    await asyncio.to_thread(_project, change, store, mac_device_id)


def reconcile_tool_policy(sync_store: SyncStore, store: ChatStore, *, mac_device_id: str) -> int:
    """Rewrite the global and project ``tool_policy`` rows from the change log.

    Every ``tool_toggle`` record in the log is projected again, under the same
    rules as :func:`project_change`: an upsert sets its row and a tombstone
    removes it. A row already equal to its record is left alone, so a second pass
    writes nothing. Rows the log does not name are left alone too (the backfill
    gives each a record first), and chat rows are never touched. It first removes
    any project row that switches a phone tool on. Only toggle records are read,
    so no other record's payload is decrypted. Blocking: run it on a worker
    thread, and only while the store is unlocked.

    Arguments:
        sync_store: The canonical change log.
        store: The canonical chat store holding ``tool_policy``.
        mac_device_id: The Mac's own device id (see :func:`project_change`).

    Returns:
        How many rows were written or removed.
    """
    written = _drop_phone_tools_on_below_global(store)
    since = 0
    while page := sync_store.changes_since(since, RECONCILE_PAGE, entity=TOOL_TOGGLE):
        for change in page:
            if _project(change, store, mac_device_id):
                written += 1
        since = page[-1].seq or since
    return written


async def backfill_tool_policy(hub: SyncHub, store: ChatStore, *, mac_device_id: str) -> int:
    """Publish every global or project ``tool_policy`` row the log is behind on.

    Run at startup before :func:`reconcile_tool_policy`, so rows written outside
    the log (the mini's switches from the mac-app, or any write that bypassed it)
    are neither lost to the reconcile nor hidden from the phone. A row is
    published when the log has no record for it, or only one older than the row,
    as a ``tool_toggle`` upsert stamped with the row's own time in milliseconds
    and the Mac's device id. A row whose record is as new or newer is skipped, so
    a second run publishes nothing. It first removes any project row that
    switches a phone tool on, so such a row is never published.

    Arguments:
        hub: The sync hub; each record goes through :meth:`SyncHub.publish`, so it
            fans out to open sessions and runs the projection hook.
        store: The canonical chat store holding ``tool_policy``.
        mac_device_id: The Mac's own device id, stamped as ``updated_by``.

    Returns:
        How many records the log accepted.
    """
    await asyncio.to_thread(_drop_phone_tools_on_below_global, store)
    rows = await asyncio.to_thread(store.list_tool_policies)
    published = 0
    for row in rows:
        change = _backfill_change(row, mac_device_id)
        if change is None:
            continue
        record = await asyncio.to_thread(hub.store.get, change.id)
        if record is not None and record.updated_at >= change.updated_at:
            continue
        outcome = await hub.publish(change)
        if outcome.status == "applied":
            published += 1
        else:
            _logger.warning(
                "tool policy backfill: the log did not accept %s (%s)", change.id, outcome.status
            )
    return published


async def publish_tool_toggle(
    hub: SyncHub,
    store: ChatStore,
    *,
    tool_name: str,
    scope: Literal["global", "project"],
    scope_id: str | None,
    enabled: bool | None,
    confirm: ConfirmChoice,
    mac_device_id: str,
    updated_at_ms: int | None,
) -> ToolPolicy | None:
    """Publish one Mac-side tool switch through the change log and return its row.

    The change is stamped with the Mac's device id. With no ``updated_at_ms`` it is
    stamped now, or one millisecond past the newest record or row it replaces when
    that is later, so an unstamped Mac edit is always the newest write (a phone
    whose clock runs ahead cannot make it lose). The hub's projection hook writes
    the ``tool_policy`` row; last-write-wins is the log's. The read, the stamp and
    the publish run under one process-wide lock, so two Mac writes to one key at
    once never tie. That section runs to completion even when the caller is
    cancelled, and keeps the lock until it does.

    Arguments:
        hub: The sync hub the change is published through.
        store: The canonical chat store holding ``tool_policy``.
        tool_name: The registry name of the tool.
        scope: ``global`` or ``project`` (chat rows never sync).
        scope_id: The project id for ``project``, None for ``global``.
        enabled: The switch, or None to publish a tombstone (inherit).
        confirm: The confirmation to record, None for the tier default, or
            :data:`KEEP_CONFIRM` to carry the stronger of the log record's and the
            row's, so a plain switch never resets an escalation.
        mac_device_id: The Mac's own device id, stamped as ``updated_by``.
        updated_at_ms: The edit's own clock in milliseconds, or None to stamp it.

    Returns:
        The row after the publish (the winner's, when the edit lost), the log's
        winning record as a row when the projection has not written it yet, or
        None when the winner is a tombstone (nothing is stored at that key). A
        tombstone with nothing to remove publishes nothing and returns None.

    Raises:
        ValueError: If the log rejects the change as malformed.
        RuntimeError: If the current task holds the hub's ordering lock (an
            ``on_applied`` hook, say), where the publish could only hang.
    """
    # The publish runs in a task of its own, which the hub's re-entry check cannot
    # trace back to this caller, so refuse here, before spawning it.
    hub.refuse_reentry()
    key_scope = GLOBAL_SCOPE if scope == "global" else str(scope_id)
    change_id = tool_toggle_id(key_scope, tool_name)
    lock = _publish_lock()

    async def locked() -> ToolPolicy | None:
        async with lock:
            return await _publish_tool_toggle_locked(
                hub,
                store,
                change_id=change_id,
                key_scope=key_scope,
                tool_name=tool_name,
                scope=scope,
                scope_id=scope_id,
                enabled=enabled,
                confirm=confirm,
                mac_device_id=mac_device_id,
                updated_at_ms=updated_at_ms,
            )

    # One shielded task holds the lock from the read through the publish. The hub
    # finishes a publish whose caller was cancelled (a client disconnect, say), so
    # releasing the lock at the cancel would let the next unstamped write read the
    # record before that publish lands, stamp the same time, and tie with it. The
    # hub tracks the task, so shutdown waits for it too.
    task = asyncio.ensure_future(locked())
    hub.track(task)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # The caller is gone, so nobody will see a failure: log it here.
        task.add_done_callback(_log_orphaned_publish)
        raise


def _log_orphaned_publish(task: asyncio.Future[ToolPolicy | None]) -> None:
    """Log the failure of a toggle publish whose caller was cancelled."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        _logger.error("a tool toggle publish failed after its caller left", exc_info=exc)


async def _publish_tool_toggle_locked(
    hub: SyncHub,
    store: ChatStore,
    *,
    change_id: str,
    key_scope: str,
    tool_name: str,
    scope: Literal["global", "project"],
    scope_id: str | None,
    enabled: bool | None,
    confirm: ConfirmChoice,
    mac_device_id: str,
    updated_at_ms: int | None,
) -> ToolPolicy | None:
    """The body of :func:`publish_tool_toggle`, run under the publish lock."""
    record = await asyncio.to_thread(hub.store.get, change_id)
    row = await asyncio.to_thread(store.get_tool_policy, tool_name, scope, scope_id)
    live = record if record is not None and not record.is_delete else None
    if enabled is None and live is None and row is None:
        return None
    stamp = updated_at_ms if updated_at_ms is not None else _next_stamp(record, row)
    if enabled is None:
        change = Change(
            entity=TOOL_TOGGLE,
            id=change_id,
            op="delete",
            updated_at=stamp,
            updated_by=mac_device_id,
        )
    else:
        chosen = _kept_confirm(live, row) if confirm == KEEP_CONFIRM else confirm
        change = Change(
            entity=TOOL_TOGGLE,
            id=change_id,
            op="upsert",
            updated_at=stamp,
            updated_by=mac_device_id,
            fields={
                "tool_id": tool_name,
                "scope": key_scope,
                "enabled": enabled,
                "confirm": chosen or "default",
            },
        )
    outcome = await hub.publish(change)
    if outcome.status == "rejected":
        raise ValueError(f"the change log rejected {change_id}: {outcome.reason}")
    current = await asyncio.to_thread(store.get_tool_policy, tool_name, scope, scope_id)
    if current is not None:
        return current
    # The hook stood down (the acceptor is pausing), so answer from the log.
    winner = await asyncio.to_thread(hub.store.get, change_id)
    desired = _desired(winner) if winner is not None else None
    if desired is None:
        return None  # The winner is a tombstone: nothing is stored at this key.
    return ToolPolicy(
        tool_name=tool_name,
        scope=scope,
        scope_id=scope_id,
        enabled=desired.enabled,
        confirm=desired.confirm,
        updated_at=desired.updated_at,
    )


async def replace_project_toggles(
    hub: SyncHub,
    store: ChatStore,
    *,
    project_id: str,
    overrides: Mapping[str, bool],
    mac_device_id: str,
) -> None:
    """Make a project's toggles exactly ``overrides`` by publishing through the log.

    The replacement ``PATCH /v1/projects`` describes: a tool in the map is
    published on or off (keeping its confirmation) unless its row and live record
    already say so, and every other tool the project has a row or a live record
    for is tombstoned, so it inherits again. The caller validates the map.

    Arguments:
        hub: The sync hub the changes are published through.
        store: The canonical chat store holding ``tool_policy``.
        project_id: The project whose toggles are replaced.
        overrides: Tool name to enabled, the whole new set.
        mac_device_id: The Mac's own device id, stamped as ``updated_by``.
    """
    rows = await asyncio.to_thread(store.project_tool_overrides, project_id)
    live = await asyncio.to_thread(live_project_toggles, hub.store, project_id)
    for tool_name, enabled in overrides.items():
        record = live.get(tool_name)
        record_agrees = record is None or (record.fields or {}).get("enabled") == enabled
        if rows.get(tool_name) == enabled and record_agrees:
            continue
        await publish_tool_toggle(
            hub,
            store,
            tool_name=tool_name,
            scope="project",
            scope_id=project_id,
            enabled=enabled,
            confirm=KEEP_CONFIRM,
            mac_device_id=mac_device_id,
            updated_at_ms=None,
        )
    for tool_name in sorted((rows.keys() | live.keys()) - overrides.keys()):
        await publish_tool_toggle(
            hub,
            store,
            tool_name=tool_name,
            scope="project",
            scope_id=project_id,
            enabled=None,
            confirm=None,
            mac_device_id=mac_device_id,
            updated_at_ms=None,
        )


async def tombstone_project_toggles(
    hub: SyncHub, store: ChatStore, *, project_id: str, mac_device_id: str
) -> int:
    """Publish a tombstone for every live toggle record of a deleted project.

    Run before the project is deleted from the store, so neither a reconcile nor
    a phone mirror keeps a switch for a project that no longer exists, whatever
    fails after. It is idempotent (a key with no live record publishes nothing),
    so a delete that failed later can simply be retried. Records for tools this
    build does not register are tombstoned too.

    Arguments:
        hub: The sync hub the tombstones are published through.
        store: The canonical chat store holding ``tool_policy``.
        project_id: The project being deleted.
        mac_device_id: The Mac's own device id, stamped as ``updated_by``.

    Returns:
        How many tombstones were published.
    """
    live = await asyncio.to_thread(live_project_toggles, hub.store, project_id)
    for tool_name in sorted(live):
        await publish_tool_toggle(
            hub,
            store,
            tool_name=tool_name,
            scope="project",
            scope_id=project_id,
            enabled=None,
            confirm=None,
            mac_device_id=mac_device_id,
            updated_at_ms=None,
        )
    return len(live)


def live_project_toggles(sync_store: SyncStore, project_id: str) -> dict[str, Change]:
    """Return a project's live (not tombstoned) ``tool_toggle`` records by tool name.

    Blocking: it pages through every toggle record, so run it on a worker thread.

    Arguments:
        sync_store: The canonical change log.
        project_id: The project whose records to read.

    Returns:
        Tool name to its newest upsert record.
    """
    prefix = f"tool:{project_id}:"
    live: dict[str, Change] = {}
    since = 0
    while page := sync_store.changes_since(since, RECONCILE_PAGE, entity=TOOL_TOGGLE):
        for change in page:
            if change.id.startswith(prefix) and not change.is_delete:
                live[change.id.removeprefix(prefix)] = change
        since = page[-1].seq or since
    return live


def _next_stamp(record: Change | None, row: ToolPolicy | None) -> int:
    """Stamp an unstamped Mac edit: now, or just past whatever it replaces."""
    stamp = time.time_ns() // 1_000_000
    if record is not None:
        stamp = max(stamp, record.updated_at + 1)
    if row is not None:
        stamp = max(stamp, _ms(row.updated_at) + 1)
    return stamp


def _kept_confirm(record: Change | None, row: ToolPolicy | None) -> ConfirmPolicy | None:
    """The stronger of a live record's and a row's confirmation (None is the default).

    They differ only when a phone record was clamped (the row kept the stronger
    value) or a row was written outside the log; taking the stronger never
    resets an escalation.
    """
    held: list[ConfirmPolicy | None] = []
    if record is not None:
        desired = _desired(record)
        if desired is not None:
            held.append(desired.confirm)
    if row is not None:
        held.append(row.confirm)
    if not held:
        return None
    return max(held, key=lambda confirm: _CONFIRM_RANK[confirm])


def _backfill_change(row: ToolPolicy, mac_device_id: str) -> Change | None:
    """Build the ``tool_toggle`` record for one row, or None if it does not sync."""
    if row.scope not in ("global", "project"):
        return None  # Chat-scope rows are Mac-only and never sync.
    if not is_registered_tool(row.tool_name):
        first = row.tool_name not in _warned_unregistered
        _warned_unregistered.add(row.tool_name)
        log = _logger.warning if first else _logger.debug
        log("tool policy backfill: %s is not a registered tool; not publishing it", row.tool_name)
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
        updated_at=_ms(row.updated_at),
        updated_by=mac_device_id,
        fields={
            "tool_id": row.tool_name,
            "scope": scope,
            "enabled": row.enabled,
            "confirm": row.confirm or "default",
        },
    )


def _project(change: Change, store: ChatStore, mac_device_id: str) -> bool:
    """Make the row one toggle record names match it; return whether it was written.

    A guard that changes the outcome is logged at info only when the store is
    written; a record whose guarded outcome the row already holds is a no-op
    logged at debug, so a repeated reconcile is silent.
    """
    target = _target(change, store)
    if target is None:
        return False
    key = (target.tool_name, target.scope, target.scope_id)
    current = store.get_tool_policy(*key)
    if current is not None and change.updated_at < _ms(current.updated_at):
        _logger.warning(
            "tool projection: %s is older than its row (written outside the log); skipping it",
            change.id,
        )
        return False
    from_phone = change.updated_by != mac_device_id
    phone_on_below_global = _phone_on_below_global(change, target)
    row = None if phone_on_below_global else _desired(change)
    if row is None:
        if current is None:
            if phone_on_below_global:
                _logger.debug(
                    "tool projection: %s switches a phone tool on below global", change.id
                )
            return False
        if from_phone and _CONFIRM_RANK[current.confirm] > _CONFIRM_RANK[None]:
            return _refuse_removal(change, store, current)
        removed = store.delete_tool_policy(*key)
        if removed and phone_on_below_global:
            _logger.info(
                "tool projection: %s switches a phone tool on below global; "
                "cleared that project row so it inherits global",
                change.id,
            )
        return removed
    # With no row the tool runs at its tier default, so that is what a phone
    # record is measured against.
    held = current.confirm if current is not None else None
    clamped = from_phone and _CONFIRM_RANK[row.confirm] < _CONFIRM_RANK[held]
    if clamped:
        asked = row.confirm or "default"
        row = _Row(enabled=row.enabled, confirm=held, updated_at=row.updated_at)
    if (
        current is not None
        and current.enabled == row.enabled
        and current.confirm == row.confirm
        and current.updated_at == row.updated_at
    ):
        if clamped:
            _logger.debug("tool projection: %s already holds its kept confirm", change.id)
        return False
    store.set_tool_policy(*key, row.enabled, row.confirm, updated_at=row.updated_at)
    if clamped:
        _logger.info(
            "tool projection: a phone may not lower %s's confirm from %s to %s; kept %s",
            change.id,
            held or "default",
            asked,
            held or "default",
        )
    return True


def _refuse_removal(change: Change, store: ChatStore, current: ToolPolicy) -> bool:
    """Keep a row a phone record would drop, since that would lower its confirm.

    The record is a tombstone, or an upsert that switches a phone tool on below
    global (which clears the project row); either way the row would go.

    The row keeps its state but takes the record's time, so the refusal is
    recorded once: a later pass over the same record finds the row already at
    that time and has nothing to do. Returns whether the row was written.
    """
    if _ms(current.updated_at) == change.updated_at:
        _logger.debug("tool projection: %s was already refused", change.id)
        return False
    store.set_tool_policy(
        current.tool_name,
        current.scope,
        current.scope_id,
        current.enabled,
        current.confirm,
        updated_at=change.updated_at / 1000,
    )
    _logger.info(
        "tool projection: %s from a phone would drop a row whose confirm is %s; kept the row",
        change.id,
        current.confirm,
    )
    return True


def _drop_phone_tools_on_below_global(store: ChatStore) -> int:
    """Remove every project row that switches a phone tool on; return how many.

    A phone tool can only be on globally, and the Mac refuses to write such a row
    now, but one can survive from before that rule (the interim REST route, or a
    migration). Each startup pass removes them so the scope inherits global, with
    one log line naming them.
    """
    stale = [
        row
        for row in store.list_tool_policies()
        if row.scope == "project" and row.enabled and is_phone_tool(row.tool_name)
    ]
    for row in stale:
        store.delete_tool_policy(row.tool_name, row.scope, row.scope_id)
    if stale:
        _logger.info(
            "tool policy: removed %d project rows that switched a phone tool on: %s",
            len(stale),
            ", ".join(f"{row.tool_name} for project {row.scope_id}" for row in stale),
        )
    return len(stale)


def _target(change: Change, store: ChatStore) -> _Target | None:
    """Return the row a toggle record names, or None when it must not be projected."""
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
        return _Target(tool_name=tool_name, scope="global", scope_id=None)
    if store.get_project(scope) is None:
        # A tombstone for a project the Mac already deleted is the normal end of
        # a project delete (its rows went with it), so only an upsert warns.
        log = _logger.debug if change.is_delete else _logger.warning
        log(
            "tool projection: project %s is not on this Mac; keeping %s in the log only",
            scope,
            change.id,
        )
        return None
    return _Target(tool_name=tool_name, scope="project", scope_id=scope)


def _phone_on_below_global(change: Change, target: _Target) -> bool:
    """Whether an upsert switches a phone tool on at project scope (not allowed)."""
    return (
        not change.is_delete
        and target.scope == "project"
        and bool((change.fields or {}).get("enabled"))
        and is_phone_tool(target.tool_name)
    )


def _desired(change: Change) -> _Row | None:
    """Return the row a record says should exist, or None for no row (inherit)."""
    if change.is_delete:
        return None
    fields = change.fields or {}
    confirm = fields.get("confirm", "default")
    return _Row(
        enabled=bool(fields.get("enabled")),
        confirm=None if confirm == "default" else confirm,
        updated_at=change.updated_at / 1000,
    )


def _ms(seconds: float) -> int:
    """Convert a ``tool_policy`` timestamp (seconds) to the wire's milliseconds."""
    return round(seconds * 1000)
