# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""``Lazy`` must forward every method of the object it holds, ``get`` included."""

from __future__ import annotations

from typing import Any, cast

from orchestrator.lazy import Lazy
from orchestrator.sync import Change, tool_toggle_id
from orchestrator.sync_store import InMemorySyncStore


def test_lazy_forwards_get_with_an_argument_to_the_held_store() -> None:
    """``SyncStore.get(entity_id)`` takes an argument and must not hit the holder's own accessor."""
    log = InMemorySyncStore()
    entity_id = tool_toggle_id("global", "web_search")
    log.apply_change(
        Change(
            entity="tool_toggle",
            id=entity_id,
            op="upsert",
            updated_at=1_790_000_000_123,
            updated_by="bb" * 32,
            fields={
                "tool_id": "web_search",
                "scope": "global",
                "enabled": True,
                "confirm": "always",
            },
        )
    )

    lazy = cast("Any", Lazy(lambda: log))

    record = lazy.get(entity_id)
    assert record is not None
    assert record.id == entity_id


def test_lazy_resolve_builds_once_and_returns_the_object() -> None:
    """The holder's own accessor is ``resolve`` and builds the object a single time."""
    calls: list[int] = []

    def build() -> object:
        calls.append(1)
        return object()

    lazy = Lazy(build)
    assert not lazy.built
    first = lazy.resolve()
    assert lazy.resolve() is first
    assert lazy.built
    assert calls == [1]
