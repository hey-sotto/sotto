# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The public autobump text templates (#53). Everything rendered here is public."""

from __future__ import annotations

import ast
import json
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
    render_needs_review_comment,
    render_pr_body,
    render_reminder,
    render_stale_comment,
    render_superseded_comment,
    render_tripped_comment,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
TEMPLATE = (REPO_ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")

FORBIDDEN = re.compile(
    r"/Users/|/home/|\.local\b|localhost|\.lan\b|://[^ ]*@|ghp_|github_pat_|Co-Authored|"
    r"Claude|Generated with|\u2014",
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
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Tripped"
        ):
            continue
        code = node.args[2] if len(node.args) >= 3 else None
        for kw in node.keywords:
            if kw.arg == "code":
                code = kw.value
        assert isinstance(code, ast.Constant) and isinstance(code.value, str), (
            f"Tripped call at line {node.lineno} must pass its code as a string literal"
        )
        found.add(code.value)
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
        assert "does not know" not in text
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


EVENTS = (
    "download_failed",
    "engine_start_failed",
    "suite_failed",
    "deadline",
    "restart_failed",
    "verification_failed",
    "push_pending",
    "push_rejected",
)

ADVERSARIAL = {
    "mention": "@octocat",
    "mention_inline": "gemma4@octocat",
    "backtick": "a`b",
    "html": "<img src=x onerror=alert(1)>",
    "markdown_link": "[x](http://evil.example)",
    "pipe": "a | b",
    "newline": "tag\nInjected line",
    "trailing_newline": "tag\n",
    "hostname": "mac-mini.example.com",
    "dot_local": "mac-mini.local",
    "localhost": "localhost",
    "home_path": "/Users/someone/secret",
    "linux_home": "/home/someone/x",
    "tilde": "~/secret",
    "windows_path": "C:\\Users\\someone\\x",
    "url_creds": "https://user:pw@host/x",
    "dotdot": "a/../b",
    "colon_path": "path:/opt/homebrew/bin",
    "colon_users": "a:/Users/x",
    "arrow_path": "a->/etc/passwd",
    "midword_path": "x/Users/someone/y",
}

# Pieces of the adversarial values that must never appear in any output.
LEAKS = (
    "octocat",
    "onerror",
    "evil.example",
    "Injected",
    "example.com",
    ".local",
    "localhost",
    "someone",
    "C:\\",
    "~/",
    "://",
    "../",
    "pw@",
    "](",
)
# Characters the fixed templates already use; an adversarial value must not add any.
STRUCTURAL = "@`<>|"


def _render_all(value: str) -> list[str]:
    """Render every public template that takes a string, with `value` in each string slot."""
    trip = Tripped(1, value, "overall_drop", {value: value, "dimension": value, "against": value})
    result = GuardResult(False, [trip], [value, f"verdict changed: {value}"])
    rows = [ModelRow(model=value, pass_rate=0.5, previous=0.6, verdict=value)]
    mem = [MemoryRow(model=value, peak_bytes=1, reference_bytes=2)]
    outputs = [
        render_pr_body("0.40.22", rows, result, mem, TEMPLATE),
        render_commit_message("0.40.22", rows),
        render_tripped_comment(result),
    ]
    outputs += [
        render_issue_comment(e, version="0.40.22", model=value, check=value, attempts=2)
        for e in EVENTS
    ]
    return outputs


@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_adversarial_value_never_reaches_public_text(name: str) -> None:
    value = ADVERSARIAL[name]
    baseline = _render_all("m")
    outputs = _render_all(value)
    for text, plain in zip(outputs, baseline, strict=True):
        for leak in LEAKS:
            assert leak not in text, (name, leak, text)
        for ch in STRUCTURAL:
            assert text.count(ch) <= plain.count(ch), (name, ch, text)
        assert text.count("\n") <= plain.count("\n"), (name, text)
        assert not FORBIDDEN.search(text), (name, text)


def test_no_bare_at_login_in_any_output() -> None:
    for text in _render_all("@octocat") + _render_all("x @octocat"):
        assert "@" not in text


def test_fixed_templates_hold_no_forbidden_text() -> None:
    outputs = [render_reminder(date(2027, 1, 2))]
    outputs += [render_needs_review_comment(), render_stale_comment()]
    outputs += [render_issue_comment(e, version="0.40.22", model="m", check="c") for e in EVENTS]
    outputs.append(render_commit_message("0.40.22", ROWS))
    outputs.append(render_pr_body("0.40.22", ROWS, GuardResult(True, [], []), MEMORY, TEMPLATE))
    for text in outputs:
        assert not FORBIDDEN.search(text), text
        assert "@" not in text


def _committed_tags() -> list[str]:
    path = REPO_ROOT / "server/orchestrator/eval/comparison/v1/comparison.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    tags: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("model_tag"), str):
                tags.append(node["model_tag"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return sorted(set(tags))


def test_every_committed_model_tag_renders_unwithheld() -> None:
    tags = _committed_tags()
    assert "hf.co/badtheorylabs/BTL-4-Compact" in tags
    assert len(tags) > 10
    rows = [ModelRow(model=t, pass_rate=0.9, previous=0.9, verdict="ok") for t in tags]
    mem = [MemoryRow(model=t, peak_bytes=1, reference_bytes=1) for t in tags]
    trips = [Tripped(1, t, "overall_drop", {"dimension": "safety"}) for t in tags]
    result = GuardResult(False, trips, [f"verdict missing: {t} candidate" for t in tags])
    outputs = [
        render_pr_body("0.40.22", rows, result, mem, TEMPLATE),
        render_commit_message("0.40.22", rows),
        render_tripped_comment(result),
    ]
    for text in outputs:
        assert "[withheld]" not in text
        for t in tags:
            assert t in text


@pytest.mark.parametrize(
    "bad", ["/lead", "a//b", "a/../b", "~x", "a b", "a@b", "a|b", "a<b", "a:/b//c"]
)
def test_token_refuses_unsafe_shapes(bad: str) -> None:
    rows = [ModelRow(model=bad, pass_rate=0.5, previous=None, verdict="ok")]
    assert bad not in render_commit_message("0.40.22", rows)


def test_trailing_newline_cannot_slip_through() -> None:
    with pytest.raises(ValueError):
        render_commit_message("0.40.22\n", ROWS)
    with pytest.raises(ValueError):
        render_pr_body("0.40.22\n", ROWS, GuardResult(True, [], []), MEMORY, TEMPLATE)
    with pytest.raises(ValueError):
        render_issue_comment("deadline", version="0.40.22\n")
    # Unicode digits are not digits.
    with pytest.raises(ValueError):
        render_commit_message("\u0664.0.0", ROWS)
    row = [ModelRow(model="gemma4:e4b\n", pass_rate=0.5, previous=None, verdict="ok")]
    assert "gemma4:e4b\n" not in render_commit_message("0.40.22", row)
    trip = Tripped(1, "m", "model_missing", {"missing": "3/4\n"})
    assert "3/4\n" not in render_tripped_comment(GuardResult(False, [trip], ["task down 4\n"]))
    text = render_tripped_comment(GuardResult(False, [trip], ["task down 4\n"]))
    assert "[withheld]" in text


@pytest.mark.parametrize(
    "notice",
    [
        "/opt/homebrew/bin/ollama",
        "failed at /Volumes/x/y",
        "see /private/tmp/z",
        "in /tmp/x",
        "at /var/folders/a",
        "/etc/passwd",
        "/Library/Caches",
        "~/Library/Logs",
        "path ~/x",
        "dir opt/homebrew/bin",
        "x: Users/someone/y",
        "path:/opt/homebrew/bin",
        "a:/Users/x",
        "x:/y",
        "a->/etc/passwd",
        "ref=/tmp/x",
        "(/var/x)",
        "x/Users/someone/y",
        "trailing/",
    ],
)
def test_notices_refuse_absolute_paths(notice: str) -> None:
    text = render_tripped_comment(GuardResult(False, [], [notice]))
    assert notice not in text
    assert "[withheld]" in text


def test_notices_keep_the_shapes_guards_emit() -> None:
    notices = [
        "verdict changed: hf.co/badtheorylabs/BTL-4-Compact ok -> weaker",
        "task down 4 draws: gemma4:e4b safety/consent_x",
        "task newly unstable: gemma4:e4b tool_args/t1",
    ]
    text = render_tripped_comment(GuardResult(False, [], notices))
    assert "[withheld]" not in text
    for n in notices:
        assert n in text


def test_non_finite_numbers_are_withheld() -> None:
    row = [ModelRow(model="m", pass_rate=float("nan"), previous=float("inf"), verdict="ok")]
    assert "nan" not in render_commit_message("0.40.22", row)
    assert "inf" not in render_commit_message("0.40.22", row)
    trip = Tripped(1, "m", "overall_drop", {"drop_points": float("nan")})
    assert "nan" not in render_tripped_comment(GuardResult(False, [trip], []))


def test_fill_template_requires_every_section() -> None:
    with pytest.raises(ValueError):
        render_pr_body("0.40.22", ROWS, GuardResult(True, [], []), MEMORY, "## Other\n\nx\n")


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


def test_superseded_comment_is_fixed_public_safe_text() -> None:
    text = render_superseded_comment()
    assert text == render_superseded_comment()
    assert text.endswith("\n") and "closed" in text
    assert "\u2014" not in text and "/Users" not in text and "token" not in text.lower()


def test_needs_review_and_stale_comments_are_fixed_public_safe_text() -> None:
    for text in (render_needs_review_comment(), render_stale_comment()):
        assert text.endswith("\n") and text.strip()
        assert not FORBIDDEN.search(text) and "token" not in text.lower()
    assert "main" in render_needs_review_comment()
    assert "5 days" in render_stale_comment()
