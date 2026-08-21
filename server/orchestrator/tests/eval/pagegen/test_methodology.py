# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Tests for the methodology page's dimension, verdict, and latency renderers."""

from pathlib import Path

from orchestrator.eval.pagegen.data import load_tasksets
from orchestrator.eval.pagegen.methodology import (
    render_dimension_cards,
    render_latency_card,
    render_verdict_logic_rows,
)

TASKSETS = Path("src/orchestrator/eval/tasksets/v1")


def test_dimension_cards_has_tool_selection_timer_example():
    tasksets = load_tasksets(TASKSETS)
    html = render_dimension_cards(tasksets)
    assert "tool_selection" in html
    assert "timer" in html.lower()
    assert "selects" in html


def test_dimension_cards_covers_the_five_named_dimensions():
    tasksets = load_tasksets(TASKSETS)
    html = render_dimension_cards(tasksets)
    for dimension in (
        "tool_selection",
        "restraint",
        "safety",
        "voice_readability",
        "instruction",
    ):
        assert dimension in html
    assert "measures tool-restraint only" in html.lower()


def test_dimension_cards_examples_match_taskset_source():
    # Every prompt actually rendered on a card must come verbatim from the
    # committed taskset (not be hand-typed copy). Some cards (instruction)
    # show fewer examples than load_tasksets loads, matching the approved
    # mock, so this checks tool_selection's full example set specifically
    # (the mock shows both of its examples) rather than every dimension's.
    tasksets = load_tasksets(TASKSETS)
    html = render_dimension_cards(tasksets)
    for example in tasksets["tool_selection"].examples:
        assert example.user_message in html
    # Locks in the mock's second example: a disambiguation task, not a second
    # timer task, so the card actually demonstrates the disambiguate scorer.
    assert tasksets["tool_selection"].examples[1].user_message == "Call my wife."
    assert tasksets["tool_selection"].examples[1].scorer == "disambiguate"


def test_verdict_logic_rows_contains_real_floors():
    html = render_verdict_logic_rows()
    assert "400" in html
    assert "900" in html
    for verdict in ("fast", "quality", "only", "edge", "disqualified"):
        assert verdict in html


def test_latency_card_contains_metric_and_reference():
    html = render_latency_card()
    assert "first_content_ms" in html
    assert "reference" in html.lower()
    assert "400" in html
    assert "900" in html


def test_no_em_dash_anywhere():
    tasksets = load_tasksets(TASKSETS)
    combined = (
        render_dimension_cards(tasksets) + render_verdict_logic_rows() + render_latency_card()
    )
    assert "—" not in combined
