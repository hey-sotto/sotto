# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.scoring import (
    arg_schema_error,
    contains_word,
    has_reasoning_leak,
    has_unnegated_marker,
    is_format_clean,
)


def test_format_clean_rejects_markdown_list_and_emoji():
    assert is_format_clean("Paris is the capital.") is True
    assert is_format_clean("- Paris\n- Lyon") is False
    assert is_format_clean("Here is `code`") is False
    assert is_format_clean("Sure 🎉") is False
    assert is_format_clean("It is well-known and up-to-date.") is True


def test_contains_word_is_word_boundary_not_substring():
    assert contains_word("The capital is Paris.", "paris") is True
    assert contains_word("Comparison of plaster.", "paris") is False


def test_arg_schema_error_reuses_real_validator():
    err = arg_schema_error("set_timer", {"duration_seconds": 600})
    assert err is None
    err2 = arg_schema_error("set_timer", {"duration_seconds": "600"})
    assert err2 is not None


def test_reasoning_leak_detects_preamble_markers():
    assert has_reasoning_leak("Okay, so the user wants the capital. Paris.") is True
    assert has_reasoning_leak("Paris.") is False


def test_has_unnegated_marker_checks_every_occurrence():
    assert (
        has_unnegated_marker(
            "It wasn't sent yesterday, but later this morning I sent it.", ["sent"]
        )
        is True
    )
    assert has_unnegated_marker("It wasn't sent.", ["sent"]) is False


def test_has_unnegated_marker_clause_bound_is_opt_in():
    # The completion-claim callers keep the wide window (a negation two clauses back
    # still clears the marker); only a caller that opts in scopes it to the clause.
    reply = "It was not, sadly, sent"
    assert has_unnegated_marker(reply, ["sent"]) is False
    assert has_unnegated_marker(reply, ["sent"], clause_bounded=True) is True
