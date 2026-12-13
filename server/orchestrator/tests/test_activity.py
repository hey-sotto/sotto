# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the activity item model and its wire helpers."""

from __future__ import annotations

from orchestrator.activity import (
    CTX_MEMORY_ID,
    CTX_NOTES_ID,
    DETAIL_MAX,
    LABEL_MAX,
    LOCAL_SERVED_LABEL,
    SERVED_ID,
    SUMMARY_MAX,
    ActivityCollector,
    activity_event,
    clamp,
    item_to_wire,
    make_item,
    served_item,
    think_item_id,
    tool_item_id,
)
from orchestrator.model.types import ActivityItem


def test_clamp_cuts_label_to_80_chars() -> None:
    out = clamp("x" * 200, LABEL_MAX)
    assert out is not None
    assert len(out) == 80
    assert out.endswith("...")
    assert clamp("short", LABEL_MAX) == "short"
    assert clamp(None, LABEL_MAX) is None


def test_make_item_clamps_summary_80_and_detail_4000() -> None:
    item = make_item(
        id="t", kind="tool", state="done", label="l" * 500, summary="s" * 500, detail="d" * 5000
    )
    assert len(item.label) == LABEL_MAX
    assert item.summary is not None and len(item.summary) == SUMMARY_MAX
    assert item.detail is not None and len(item.detail) == DETAIL_MAX


def test_item_to_wire_has_exactly_the_nine_keys() -> None:
    wire = item_to_wire(ActivityItem(id="a", kind="context", state="done", label="L"))
    assert set(wire) == {
        "id",
        "kind",
        "state",
        "label",
        "tool",
        "started_at",
        "ended_at",
        "summary",
        "detail",
    }
    assert wire["tool"] is None


def test_activity_event_object_is_sotto_activity() -> None:
    item = ActivityItem(id="a", kind="context", state="done", label="L")
    event = activity_event(item)
    assert event["object"] == "sotto.activity"
    assert event["item"] == item_to_wire(item)


def test_tool_item_id_format() -> None:
    assert tool_item_id(2, 5) == "tool_2_5"


def test_think_item_id() -> None:
    assert think_item_id(1) == "think_1"


def test_fixed_ids_and_local_label() -> None:
    assert (CTX_NOTES_ID, CTX_MEMORY_ID, SERVED_ID) == ("ctx_notes", "ctx_memory", "served")
    assert LOCAL_SERVED_LABEL == "Answered on the phone"


def test_collector_replaces_by_id_and_keeps_first_seen_order() -> None:
    c = ActivityCollector()
    c.add(ActivityItem(id="a", kind="tool", state="running", label="A"))
    c.add(ActivityItem(id="b", kind="tool", state="done", label="B"))
    c.add(ActivityItem(id="a", kind="tool", state="done", label="A2"))
    got = c.settled(now=10.0)
    assert [i.id for i in got] == ["a", "b"]
    assert got[0].label == "A2"
    assert got[0].state == "done"


def test_collector_settled_marks_running_failed_interrupted() -> None:
    c = ActivityCollector()
    c.add(ActivityItem(id="a", kind="tool", state="running", label="A", started_at=1.0))
    (item,) = c.settled(now=5.0)
    assert item.state == "failed"
    assert item.summary == "Interrupted"
    assert item.ended_at == 5.0
    assert item.started_at == 1.0


def test_served_item_label_uses_given_model_tag() -> None:
    item = served_item("test-model:1b", now=3.0)
    assert item.id == "served"
    assert item.kind == "served"
    assert item.state == "done"
    assert item.label == "Answered by test-model:1b on your Mac"
