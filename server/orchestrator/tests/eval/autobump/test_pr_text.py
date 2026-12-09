# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The public autobump text templates (#53). Everything rendered here is public."""

from __future__ import annotations

import ast
import re
from datetime import date
from pathlib import Path

import pytest

from orchestrator.eval.autobump import guards as guards_module
from orchestrator.eval.autobump.guards import CODES, GuardResult, Tripped
from orchestrator.eval.autobump.pr_text import (
    MemoryRow,
    ModelRow,
    render_commit_message,
    render_issue_comment,
    render_pr_body,
    render_reminder,
    render_tripped_comment,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
TEMPLATE = (REPO_ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")

FORBIDDEN = re.compile(
    r"/Users/|/home/|\.local\b|localhost|\.lan\b|://[^ ]*@|ghp_|github_pat_|Co-Authored|"
    r"Claude|Generated with|—",
    re.IGNORECASE,
)

ROWS = [
    ModelRow(model="gemma4:31b-mlx", pass_rate=0.9375, previous=0.95, verdict="recommended"),
    ModelRow(model="gemma4:e4b", pass_rate=0.8, previous=None, verdict="ok"),
]
MEMORY = [
    MemoryRow(model="gemma4:31b-mlx", peak_bytes=20 * 2**30, reference_bytes=19 * 2**30),
    MemoryRow(model="gemma4:e4b", peak_bytes=5 * 2**30, reference_bytes=None),
]


def _codes_in_guards_source() -> set[str]:
    tree = ast.parse(Path(guards_module.__file__).read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Tripped"
            and len(node.args) >= 3
            and isinstance(node.args[2], ast.Constant)
        ):
            found.add(node.args[2].value)
    return found


def test_codes_tuple_matches_guards_source() -> None:
    assert set(CODES) == _codes_in_guards_source()
    assert len(CODES) == len(set(CODES))


def test_every_guard_failure_has_a_rendered_reason() -> None:
    for code in CODES:
        trip = Tripped(guard=3, model="gemma4:e4b", code=code, detail={})
        text = render_tripped_comment(GuardResult(False, [trip], []))
        assert "gemma4:e4b" in text
        assert code in text
        assert "no reason" not in text.lower()
        # A real sentence follows the code, not just the bare code.
        line = next(ln for ln in text.splitlines() if code in ln)
        assert len(line.split()) > 6, line


def test_tripped_comment_lists_number_and_limit() -> None:
    trip = Tripped(
        1,
        "gemma4:31b-mlx",
        "overall_drop",
        {"against": "reference", "drop_points": 4.0, "margin_points": 3.0},
    )
    text = render_tripped_comment(GuardResult(False, [trip], ["task down 4 draws: m d/t"]))
    assert "Guard 1" in text
    assert "4.0" in text and "3.0" in text
    assert "autobump:needs-review" in text
    assert "task down 4 draws" in text


def test_pr_body_follows_template_headings() -> None:
    result = GuardResult(True, [], ["verdict changed: gemma4:e4b ok -> weak"])
    body = render_pr_body("0.40.22", ROWS, result, MEMORY, TEMPLATE)
    template_headings = re.findall(r"^## .+$", TEMPLATE, re.MULTILINE)
    body_headings = re.findall(r"^## .+$", body, re.MULTILINE)
    assert body_headings == template_headings
    assert "0.40.22" in body
    assert "93.8%" in body
    assert "gemma4:31b-mlx" in body
    assert "verdict changed" in body
    assert "<!--" not in body


def test_pr_body_tells_reviewer_to_accept_before_merging_review_pr() -> None:
    trip = Tripped(2, "gemma4:e4b", "retried", {"attempts": 2})
    body = render_pr_body("0.40.22", ROWS, GuardResult(False, [trip], []), MEMORY, TEMPLATE)
    assert "autobump accept" in body
    assert "retried" in body


def test_commit_message_has_no_attribution() -> None:
    msg = render_commit_message("0.40.22", ROWS)
    assert msg.splitlines()[0] == "chore(eval): pin the engine to Ollama 0.40.22"
    assert "gemma4:31b-mlx" in msg
    assert "Co-Authored" not in msg
    assert not FORBIDDEN.search(msg)


def test_version_must_be_typed() -> None:
    with pytest.raises(ValueError):
        render_commit_message("0.40.22; rm -rf", ROWS)
    with pytest.raises(ValueError):
        render_pr_body("../x", ROWS, GuardResult(True, [], []), MEMORY, TEMPLATE)


def test_no_home_path_or_host_name_in_any_template() -> None:
    evil = "/Users/someone/secret.local"
    trips = [
        Tripped(
            1,
            evil,
            code,
            {"dimension": evil, "against": "http://user:pw@localhost/x", "n": 3, "r": 0.5},
        )
        for code in CODES
    ]
    result = GuardResult(False, trips, [f"verdict changed: {evil}", "task down 4 draws: a b/c"])
    rows = [ModelRow(model=evil, pass_rate=0.5, previous=0.6, verdict=evil)]
    mem = [MemoryRow(model=evil, peak_bytes=1, reference_bytes=2)]
    outputs = [
        render_pr_body("0.40.22", rows, result, mem, TEMPLATE),
        render_commit_message("0.40.22", rows),
        render_tripped_comment(result),
        render_reminder(date(2027, 1, 2)),
    ]
    outputs += [
        render_issue_comment(
            event, version="0.40.22", model=evil, check=evil, attempts=2, urgent=True
        )
        for event in (
            "download_failed",
            "engine_start_failed",
            "suite_failed",
            "deadline",
            "restart_failed",
            "verification_failed",
            "push_pending",
        )
    ]
    for text in outputs:
        assert not FORBIDDEN.search(text), text
        assert "someone" not in text
    # Safe values still appear.
    assert "0.40.22" in outputs[1]


def test_issue_comment_rejects_unknown_event_and_free_text() -> None:
    with pytest.raises(ValueError):
        render_issue_comment("nope", version="0.40.22")
    with pytest.raises(TypeError):
        render_issue_comment("deadline", version="0.40.22", log_tail="boom")  # type: ignore[call-arg]


def test_issue_comment_restart_failed_is_urgent() -> None:
    text = render_issue_comment("restart_failed", version="0.40.22", attempts=3)
    assert "urgent" in text.lower()
    assert "paused" in text


def test_reminder_holds_only_the_date() -> None:
    text = render_reminder(date(2027, 1, 2))
    assert "2027-01-02" in text
    assert "set-token" in text
