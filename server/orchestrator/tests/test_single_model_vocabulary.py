# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Guard: the model-tier vocabulary is gone from the code, the specs and the docs.

sotto runs one server model since #418. The tier aliases, the per-tier settings
and the router knobs were removed, and a leftover mention in a spec, a deploy
file or a comment would describe a system that no longer exists. This test scans
the live sources for that vocabulary. History stays outside the scan on purpose:
``docs/benchmarks/``, ``docs/superpowers/``, ``CHANGELOG.md`` and the report
converter in ``scripts/`` record what the tiers were.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

SCANNED = [
    "server",
    "mac-app/Sources",
    "app/app/src/main",
    "docs/specs",
    "docs/index.html",
    "docs/architecture.md",
    "docs/quickstart.md",
    "deploy",
    ".github",
    "README.md",
    "CONTRIBUTING.md",
    "CLAUDE.md",
    "app/CLAUDE.md",
    "app/app/src/main/java/com/doyledit/sotto/voice/CLAUDE.md",
    "mac-app/CLAUDE.md",
    "sidecar/CLAUDE.md",
]

ALLOWED = {
    "server/orchestrator/src/orchestrator/config.py",  # REMOVED_MODEL_ENV_VARS
    "server/orchestrator/tests/test_config.py",
    "server/orchestrator/tests/test_chat.py",  # rejects the old aliases
    "server/orchestrator/tests/test_architecture_doc.py",
    "server/orchestrator/tests/test_single_model_vocabulary.py",
    "server/orchestrator/tests/test_startup_pin.py",  # sets a removed variable
    # These assert the old report fields are gone, or convert reports that carry them.
    "server/orchestrator/tests/eval/test_baseline.py",
    "server/orchestrator/tests/eval/test_convert_reports.py",
    "server/orchestrator/tests/eval/test_eval_rest.py",
    "server/orchestrator/tests/eval/test_types.py",
}

BANNED = [
    r"sotto-fast",
    r"sotto-quality",
    r"sotto-auto(?!bump)",  # not the sotto-autobump command
    r'"sotto-local"',
    r"SOTTO_MODEL_FAST",
    r"SOTTO_MODEL_QUALITY",
    r"SOTTO_ROUTER_",
    r"tier_override",
    r"tiers_run",
    r"role_under_test",
    r"Routing between",
    r"(?i)\bfast tier\b",
    r"(?i)\bquality tier\b",
    r"(?i)tier routing",
    r"(?i)fast/quality",
]

# A sentence that records the removal may name what was removed. Keep it to the one
# sentence a reader needs to clean up an old deployment. The exemption covers that
# sentence only: a paragraph is often one long line, and the rest of it is scanned.
_REMOVAL_NOTE = "removed in #418"

# A sentence ends at a full stop, question or exclamation mark (or a semicolon), with an
# optional closing bracket or quote, followed by space.
_SENTENCE_END = re.compile(r"(?:(?<=[.!?;])|(?<=[.!?;][)\"'`]))\s+")

# Build output, caches and virtualenvs are not sources.
_SKIPPED_DIRS = {"node_modules", "build", "dist", "__pycache__"}

# The frozen record of one judging run: model replies and grader verdicts, kept
# byte for byte as the audit trail of that run.
_JUDGING_RUNS = re.compile(r"^server/orchestrator/eval/judging/v\d+/run-[^/]+/")
# The frozen prompt-notes tuning rounds and acceptance runs (#419): decision.json hashes
# their old-shape reports, so they stay byte for byte as recorded.
_TUNING_RUNS = re.compile(r"^server/orchestrator/eval/tuning/v\d+/runs/")


def _files(roots: list[str]) -> Iterator[Path]:
    """Yield every text file under the scanned roots.

    Arguments:
        roots: Paths relative to the repository root, each a file or a directory.

    Yields:
        Each text file, skipping hidden directories, build output, binaries, the
        judging run artifacts and the tuning run artifacts.
    """
    for root in roots:
        path = REPO / root
        if path.is_file():
            yield path
            continue
        for current, dirs, names in os.walk(path):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIPPED_DIRS]
            for name in names:
                file = Path(current) / name
                rel = file.relative_to(REPO).as_posix()
                if _JUDGING_RUNS.match(rel) or _TUNING_RUNS.match(rel):
                    continue
                with file.open("rb") as handle:
                    if b"\0" in handle.read(8192):
                        continue
                yield file


def _hits(text: str) -> list[tuple[int, str]]:
    """Find the banned terms in a text, outside any sentence that records the removal.

    Arguments:
        text: The file's text.

    Returns:
        One (line number, pattern) pair per banned pattern found in a sentence.
    """
    hits = []
    for number, line in enumerate(text.splitlines(), start=1):
        for sentence in _SENTENCE_END.split(line):
            if _REMOVAL_NOTE in sentence:
                continue
            hits += [(number, p) for p in BANNED if re.search(p, sentence)]
    return hits


def test_the_removal_sentence_may_name_what_was_removed() -> None:
    assert _hits("These were removed in #418 (`SOTTO_MODEL_FAST`).") == []


def test_another_sentence_on_the_same_line_is_still_scanned() -> None:
    line = "These were removed in #418 (`SOTTO_MODEL_FAST`). Set SOTTO_MODEL_QUALITY here."
    assert _hits(line) == [(1, r"SOTTO_MODEL_QUALITY")]


def test_a_closing_bracket_or_semicolon_still_ends_the_removal_sentence() -> None:
    assert _hits("Gone, removed in #418 (see the notes.) Set SOTTO_MODEL_FAST.") == [
        (1, r"SOTTO_MODEL_FAST")
    ]
    assert _hits("Gone, removed in #418; set SOTTO_MODEL_FAST.") == [(1, r"SOTTO_MODEL_FAST")]


def test_the_autobump_command_name_is_not_a_router_alias() -> None:
    assert _hits("Run sotto-autobump set-token on the mini.") == []


@pytest.mark.parametrize(
    "text",
    ["sotto-auto", "model sotto-auto here", "sotto-autopilot", "sotto-auto-bump", "sotto-autoX"],
)
def test_the_router_alias_stays_banned(text: str) -> None:
    assert _hits(text) == [(1, r"sotto-auto(?!bump)")]


def test_the_scan_covers_the_named_roots() -> None:
    # A renamed root would make the scan pass by finding nothing.
    for root in SCANNED:
        assert (REPO / root).exists(), f"{root} is scanned but does not exist"


def test_no_tier_vocabulary_is_left() -> None:
    hits = []
    for path in _files(SCANNED):
        rel = path.relative_to(REPO).as_posix()
        if rel in ALLOWED:
            continue
        hits += [f"{rel}:{n}: {p}" for n, p in _hits(path.read_text(errors="ignore"))]
    assert hits == []
