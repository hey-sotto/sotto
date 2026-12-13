# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The agent activity list: item helpers, wire shape and the settled collector.

An activity item describes one thing the agent did in a turn (a tool call, a
context lookup, thinking, where the reply was served). Items stream as
``sotto.activity`` events and settle into a list stored with the reply.
"""

from __future__ import annotations

from dataclasses import replace

from orchestrator.model.types import ActivityItem, ActivityKind, ActivityState, TurnContext

LABEL_MAX = 80
SUMMARY_MAX = 80
DETAIL_MAX = 4000

CTX_NOTES_ID = "ctx_notes"
CTX_MEMORY_ID = "ctx_memory"
SERVED_ID = "served"

LOCAL_SERVED_LABEL = "Answered on the phone"

_ELLIPSIS = "..."


def clamp(text: str | None, limit: int) -> str | None:
    """Cut text to at most ``limit`` characters, ending in ``...`` when cut.

    Arguments:
        text: The text to bound, or None.
        limit: The maximum length of the result, ellipsis included.

    Returns:
        The text unchanged when it fits, the cut text otherwise, or None.
    """
    if text is None or len(text) <= limit:
        return text
    return text[: limit - len(_ELLIPSIS)] + _ELLIPSIS


def make_item(
    *,
    id: str,
    kind: ActivityKind,
    state: ActivityState,
    label: str,
    tool: str | None = None,
    started_at: float | None = None,
    ended_at: float | None = None,
    summary: str | None = None,
    detail: str | None = None,
) -> ActivityItem:
    """Build an item with its label, summary and detail clamped to their limits.

    Arguments:
        id: The item id.
        kind: The item kind.
        state: The item state.
        label: The title, clamped to ``LABEL_MAX``.
        tool: The tool name for a tool item.
        started_at: Unix seconds the item began.
        ended_at: Unix seconds the item settled.
        summary: The one-line outcome, clamped to ``SUMMARY_MAX``.
        detail: The longer body, clamped to ``DETAIL_MAX``.

    Returns:
        The bounded item.
    """
    return ActivityItem(
        id=id,
        kind=kind,
        state=state,
        label=clamp(label, LABEL_MAX) or "",
        tool=tool,
        started_at=started_at,
        ended_at=ended_at,
        summary=clamp(summary, SUMMARY_MAX),
        detail=clamp(detail, DETAIL_MAX),
    )


def item_to_wire(item: ActivityItem) -> dict[str, object]:
    """Render an item as its nine-key wire object.

    Arguments:
        item: The item to render.

    Returns:
        A dict with every key present, ``None`` for the unset ones.
    """
    return {
        "id": item.id,
        "kind": item.kind,
        "state": item.state,
        "label": item.label,
        "tool": item.tool,
        "started_at": item.started_at,
        "ended_at": item.ended_at,
        "summary": item.summary,
        "detail": item.detail,
    }


def item_from_wire(wire: dict[str, object]) -> ActivityItem:
    """Rebuild an item from its stored wire dict, never leaving it ``running``.

    A stored item is settled when written, so a ``running`` one can only be damage
    (an older row, a hand edit). It is read as interrupted rather than replayed live.

    Arguments:
        wire: A dict as ``item_to_wire`` writes it.

    Returns:
        The item, with a ``running`` state replaced by ``failed`` and "Interrupted".
    """
    item = ActivityItem(
        id=str(wire["id"]),
        kind=wire["kind"],  # type: ignore[arg-type]
        state=wire["state"],  # type: ignore[arg-type]
        label=str(wire.get("label") or ""),
        tool=wire.get("tool"),  # type: ignore[arg-type]
        started_at=wire.get("started_at"),  # type: ignore[arg-type]
        ended_at=wire.get("ended_at"),  # type: ignore[arg-type]
        summary=wire.get("summary"),  # type: ignore[arg-type]
        detail=wire.get("detail"),  # type: ignore[arg-type]
    )
    if item.state == "running":
        return replace(item, state="failed", summary="Interrupted")
    return item


def activity_event(item: ActivityItem) -> dict[str, object]:
    """Wrap an item as the ``sotto.activity`` stream event payload.

    Arguments:
        item: The item to send.

    Returns:
        ``{"object": "sotto.activity", "item": {...}}``.
    """
    return {"object": "sotto.activity", "item": item_to_wire(item)}


def tool_item_id(round: int, index: int) -> str:
    """Return the id of a tool call item.

    Arguments:
        round: The model round, from zero.
        index: The call index within the turn.

    Returns:
        ``tool_<round>_<index>``.
    """
    return f"tool_{round}_{index}"


def think_item_id(round: int) -> str:
    """Return the id of a thinking item.

    Arguments:
        round: The model round.

    Returns:
        ``think_<round>``.
    """
    return f"think_{round}"


def served_item(model: str, *, now: float) -> ActivityItem:
    """Build the item that says which model answered.

    Arguments:
        model: The served model tag.
        now: Unix seconds, used as both start and end.

    Returns:
        A settled ``served`` item.
    """
    return make_item(
        id=SERVED_ID,
        kind="served",
        state="done",
        label=f"Answered by {model} on your Mac",
        started_at=now,
        ended_at=now,
    )


def context_items(ctx: TurnContext, *, now: float) -> list[ActivityItem]:
    """Build the settled items for the context the turn started with.

    The labels only count; the notes text and memory texts ride in ``detail``.

    Arguments:
        ctx: The turn context.
        now: Unix seconds, used as both start and end.

    Returns:
        A ``ctx_notes`` item when there are project notes, then a ``ctx_memory``
        item when there are recalled memories, each already ``done``.
    """
    items: list[ActivityItem] = []
    if ctx.project_notes:
        items.append(
            make_item(
                id=CTX_NOTES_ID,
                kind="context",
                state="done",
                label="Used project notes",
                started_at=now,
                ended_at=now,
                detail=ctx.project_notes,
            )
        )
    if ctx.memories:
        count = len(ctx.memories)
        noun = "memory" if count == 1 else "memories"
        items.append(
            make_item(
                id=CTX_MEMORY_ID,
                kind="context",
                state="done",
                label=f"Recalled {count} {noun}",
                started_at=now,
                ended_at=now,
                detail="\n".join(ctx.memories),
            )
        )
    return items


class ActivityCollector:
    """Keeps a turn's items, replaced by id, in first-seen order."""

    def __init__(self) -> None:
        self._items: dict[str, ActivityItem] = {}

    def add(self, item: ActivityItem) -> None:
        """Add an item, replacing an earlier one with the same id in place.

        Arguments:
            item: The new or updated item.
        """
        self._items[item.id] = item

    def settled(self, *, now: float) -> list[ActivityItem]:
        """Return the items with any still-running one marked interrupted.

        Arguments:
            now: Unix seconds stamped on an interrupted item's end.

        Returns:
            The items in first-seen order, none of them ``running``.
        """
        return [
            replace(i, state="failed", summary="Interrupted", ended_at=now)
            if i.state == "running"
            else i
            for i in self._items.values()
        ]


def local_served_item() -> dict[str, object]:
    """Build the wire item stamped on a phone-answered reply.

    Returns:
        The settled ``served`` item, labelled ``LOCAL_SERVED_LABEL``.
    """
    return item_to_wire(
        make_item(id=SERVED_ID, kind="served", state="done", label=LOCAL_SERVED_LABEL)
    )
