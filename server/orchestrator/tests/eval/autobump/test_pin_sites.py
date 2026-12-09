# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The pin-site manifest lists every tracked place the engine pin is written (#53)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from orchestrator.eval.autobump.pinsites import (
    EXEMPT_PATHSPECS,
    PinSiteError,
    find_pin_hits,
    load_manifest,
    rewrite_pin,
)
from orchestrator.eval.comparison_build import PINNED_ENGINE

REPO_ROOT = Path(__file__).resolve().parents[5]
MANIFEST = REPO_ROOT / "server/orchestrator/eval/autobump/pin_sites.json"


def _git(root: Path, *args: str) -> None:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(root),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / "docs").mkdir()
    (tmp_path / "a.md").write_text("pin 9.9.9 here\nand 9.9.9 again\n")
    (tmp_path / "CHANGELOG.md").write_text("9.9.9\n")
    (tmp_path / "roadmap").mkdir()
    (tmp_path / "roadmap" / "r.json").write_text("9.9.9")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def test_every_pin_hit_is_in_the_manifest() -> None:
    assert find_pin_hits(REPO_ROOT, PINNED_ENGINE) == load_manifest(MANIFEST)


def test_manifest_lists_both_pinned_engine_constants() -> None:
    manifest = load_manifest(MANIFEST)
    assert "server/orchestrator/src/orchestrator/eval/comparison_build.py" in manifest
    assert "scripts/prompt_notes_tune.py" in manifest
    for file in (
        "server/orchestrator/src/orchestrator/eval/comparison_build.py",
        "scripts/prompt_notes_tune.py",
    ):
        assert PINNED_ENGINE in (REPO_ROOT / file).read_text(encoding="utf-8")


def test_find_pin_hits_counts_and_skips_exempt_paths(temp_repo: Path) -> None:
    assert find_pin_hits(temp_repo, "9.9.9") == {"a.md": 2}


def test_find_pin_hits_counts_occurrences_not_lines(temp_repo: Path) -> None:
    (temp_repo / "one line.md").write_text("9.9.9 and 9.9.9\n")
    _git(temp_repo, "add", "one line.md")
    _git(temp_repo, "commit", "-q", "-m", "more")
    assert find_pin_hits(temp_repo, "9.9.9") == {"a.md": 2, "one line.md": 2}


def test_new_mention_is_caught(temp_repo: Path) -> None:
    manifest = find_pin_hits(temp_repo, "9.9.9")
    (temp_repo / "b.md").write_text("9.9.9\n")
    _git(temp_repo, "add", "b.md")
    _git(temp_repo, "commit", "-q", "-m", "more")
    assert find_pin_hits(temp_repo, "9.9.9") != manifest
    assert find_pin_hits(temp_repo, "9.9.9") == {**manifest, "b.md": 1}


def test_load_manifest_reads_counts(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"x.md": 2}))
    assert load_manifest(path) == {"x.md": 2}


def test_exempt_paths_include_later_artifacts() -> None:
    joined = " ".join(EXEMPT_PATHSPECS)
    for needle in ("anchor.json", "memory.json", "tests/eval/autobump/fixtures", "CHANGELOG.md"):
        assert needle in joined


def test_find_pin_hits_tolerates_non_utf8_files(temp_repo: Path) -> None:
    (temp_repo / "bin.dat").write_bytes(b"\xff\xfe 9.9.9 \x80 9.9.9")
    _git(temp_repo, "add", "bin.dat")
    _git(temp_repo, "commit", "-q", "-m", "binary")
    assert find_pin_hits(temp_repo, "9.9.9")["bin.dat"] == 2


def _fenced(pin: str, extra: str = "") -> str:
    return f"top\n<!-- pin-scan: off -->\nchecked {pin}\n<!-- pin-scan: on -->\n{extra}tail\n"


def test_text_between_the_markers_is_not_a_pin_hit(temp_repo: Path) -> None:
    (temp_repo / "fact.md").write_text(_fenced("9.9.9"))
    _git(temp_repo, "add", "fact.md")
    _git(temp_repo, "commit", "-q", "-m", "fact")
    assert find_pin_hits(temp_repo, "9.9.9") == {"a.md": 2}


def test_a_pin_literal_outside_the_markers_is_still_caught(temp_repo: Path) -> None:
    (temp_repo / "fact.md").write_text(_fenced("9.9.9", extra="live 9.9.9\n"))
    _git(temp_repo, "add", "fact.md")
    _git(temp_repo, "commit", "-q", "-m", "fact")
    assert find_pin_hits(temp_repo, "9.9.9") == {"a.md": 2, "fact.md": 1}


def test_the_rewrite_skips_the_fenced_text_only(temp_repo: Path) -> None:
    (temp_repo / "fact.md").write_text(_fenced("9.9.9", extra="live 9.9.9\n"))
    changed = rewrite_pin(temp_repo, "9.9.9", "9.9.10", {"fact.md": 1})
    assert changed == ["fact.md"]
    assert (temp_repo / "fact.md").read_text() == _fenced("9.9.9", extra="live 9.9.10\n")


def test_unbalanced_markers_are_refused(temp_repo: Path) -> None:
    (temp_repo / "bad.md").write_text("<!-- pin-scan: off -->\n9.9.9\n")
    _git(temp_repo, "add", "bad.md")
    _git(temp_repo, "commit", "-q", "-m", "bad")
    with pytest.raises(PinSiteError):
        find_pin_hits(temp_repo, "9.9.9")
