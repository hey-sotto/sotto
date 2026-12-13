# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the per-tool activity display functions."""

from __future__ import annotations

import re
from typing import Any

import pytest

from orchestrator.model.types import ToolCall, ToolResult
from orchestrator.tools import (
    TOOL_DISPLAY,
    TOOL_REGISTRY,
    ToolLabels,
    display_for,
    is_phone_tool,
    item_state_for,
    recipient_phrase,
)

_DIGITS = re.compile(r"\d{3,}")
_STATUSES = ("ok", "denied", "error", "unavailable", "timeout")


def _call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id="c1", name=name, arguments=arguments)


def _fields(labels: ToolLabels) -> list[str]:
    return [t for t in (labels.label, labels.summary, labels.detail) if t is not None]


def _search_result(n: int = 5) -> ToolResult:
    results = [
        {"title": f"Title {i}", "url": f"https://example.test/{i}", "snippet": "snip"}
        for i in range(n)
    ]
    return ToolResult(status="ok", output={"results": results})


def test_web_search_running_label_is_present_tense() -> None:
    out = display_for(_call("web_search", query="cheap jewelry"), None)
    assert out.label == "Searching the web for cheap jewelry"
    assert out.summary is None


def test_web_search_done_has_summary_and_titles_urls_detail() -> None:
    out = display_for(_call("web_search", query="cheap jewelry"), _search_result(5))
    assert out.label == "Searched the web for cheap jewelry"
    assert out.summary == "5 results"
    assert out.detail is not None
    assert "Title 0" in out.detail
    assert "https://example.test/4" in out.detail
    assert "snip" not in out.detail


def test_long_query_label_is_clamped_to_80() -> None:
    out = display_for(_call("web_search", query="q" * 500), None)
    assert len(out.label) <= 80
    done = display_for(_call("web_search", query="q" * 500), _search_result())
    assert len(done.label) <= 80


def test_web_search_survives_a_malformed_output() -> None:
    odd = ToolResult(status="ok", output={"results": "nope"})
    out = display_for(_call("web_search", query="x"), odd)
    assert out.label == "Searched the web for x"


def test_send_sms_names_a_contact_with_no_digits() -> None:
    out = display_for(_call("send_sms", to="Mum", body="hi"), None)
    assert "Mum" in out.label


@pytest.mark.parametrize("tool", ["send_sms", "place_call"])
@pytest.mark.parametrize("to", ["Mum 555", "+1 619 555 0100", "0123"])
def test_send_sms_and_place_call_say_a_contact_when_argument_has_three_digits(
    tool: str, to: str
) -> None:
    for result in (None, ToolResult(status="ok"), ToolResult(status="error")):
        out = display_for(_call(tool, to=to, body="b"), result)
        assert "a contact" in out.label
        for text in _fields(out):
            assert not _DIGITS.search(text)


def test_recipient_phrase() -> None:
    assert recipient_phrase("Mum") == "Mum"
    assert recipient_phrase("Mum 12") == "Mum 12"
    assert recipient_phrase("Mum 123") == "a contact"
    assert recipient_phrase(None) == "a contact"
    assert recipient_phrase("") == "a contact"
    assert recipient_phrase(5551234) == "a contact"


def test_phone_tool_display_ignores_result_output() -> None:
    result = ToolResult(status="ok", output={"number": "6195550100", "secret": "xyz"})
    for descriptor in TOOL_REGISTRY:
        if not is_phone_tool(descriptor.name):
            continue
        out = display_for(_call(descriptor.name), result)
        for text in _fields(out):
            assert "6195550100" not in text
            assert "xyz" not in text


def test_unknown_tool_gets_generic_label() -> None:
    assert display_for(_call("mystery"), None).label == "Using `mystery`"
    done = display_for(_call("mystery"), ToolResult(status="ok"))
    assert done.label == "Used `mystery`"


def test_generic_label_is_clamped() -> None:
    assert len(display_for(_call("m" * 300), None).label) <= 80


def test_item_state_for_maps_statuses() -> None:
    assert item_state_for(ToolResult(status="ok")) == "done"
    assert item_state_for(ToolResult(status="denied", decision="denied")) == "skipped"
    for status in ("error", "unavailable", "timeout"):
        assert item_state_for(ToolResult(status=status)) == "failed"  # type: ignore[arg-type]
    assert item_state_for(ToolResult(status="denied")) == "failed"


def test_declined_call_summary_is_declined() -> None:
    declined = ToolResult(status="denied", decision="denied")
    for name in ("send_sms", "web_search", "mystery"):
        assert display_for(_call(name, to="Mum", query="q"), declined).summary == "Declined"


def _sample_arguments(parameters: dict[str, Any]) -> dict[str, Any]:
    args: dict[str, Any] = {}
    for key, spec in parameters["properties"].items():
        kind = spec.get("type")
        if kind == "string":
            args[key] = "Mum 6195550100 Main"
        elif kind == "integer":
            args[key] = 6000
        elif kind == "boolean":
            args[key] = True
        else:
            args[key] = "x"
    return args


def test_every_declared_tool_has_a_display_or_falls_back() -> None:
    for descriptor in TOOL_REGISTRY:
        args = _sample_arguments(descriptor.parameters)
        results: list[ToolResult | None] = [None]
        results += [ToolResult(status=s, output={"x": 1}) for s in _STATUSES]  # type: ignore[arg-type]
        results.append(ToolResult(status="denied", decision="denied"))
        for result in results:
            out = display_for(_call(descriptor.name, **args), result)
            assert out.label
            assert len(out.label) <= 80
            assert out.summary is None or len(out.summary) <= 80
            assert out.detail is None or len(out.detail) <= 4000
            if is_phone_tool(descriptor.name):
                for text in _fields(out):
                    assert not _DIGITS.search(text), (descriptor.name, text)
            if result is None:
                assert out.summary is None


def test_every_phone_tool_has_an_explicit_display_function() -> None:
    for descriptor in TOOL_REGISTRY:
        if is_phone_tool(descriptor.name):
            assert descriptor.name in TOOL_DISPLAY
    assert "web_search" in TOOL_DISPLAY


def _raise(call: ToolCall, result: ToolResult | None) -> ToolLabels:
    raise RuntimeError("malformed arguments")


@pytest.mark.parametrize(
    ("result", "label", "summary"),
    [
        (None, "Using `set_timer`", None),
        (ToolResult(status="ok", output={"x": 1}), "Used `set_timer`", None),
    ],
)
def test_display_function_failure_falls_back_to_generic(
    monkeypatch: pytest.MonkeyPatch,
    result: ToolResult | None,
    label: str,
    summary: str | None,
) -> None:
    monkeypatch.setitem(TOOL_DISPLAY, "set_timer", _raise)
    out = display_for(
        ToolCall(id="c", name="set_timer", arguments={"duration_seconds": 60}), result
    )
    assert out.label == label
    assert out.summary == summary
    assert len(out.label) <= 80
