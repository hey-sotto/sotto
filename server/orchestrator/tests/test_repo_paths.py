# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard: no tracked file still names the old repository path.

The project lives at ``hey-sotto/sotto``. The old owner path must not creep back into docs,
scripts, workflows or tests. The custom domain, the owner's login as an assignee or author, and
reverse-domain identifiers are not repository paths and are not matched here.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# Built from two halves so this file does not contain the literal it forbids.
OLD_PATH = "doyled-it" + "/sotto"

# Tracked files allowed to keep the old path, each with the reason.
ALLOWED = {
    # Issue refs and URLs point at the archived repo until the issues are transferred and the
    # roadmap is remapped in a later change.
    "roadmap/production-readiness/roadmap.json",
}


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=True
    ).stdout
    return [name for name in out.decode().split("\0") if name]


def names_old_path(data: bytes) -> bool:
    """Whether raw file bytes name the old path, ignoring case and any text encoding errors."""
    return OLD_PATH.encode() in data.lower()


def _readable(name: str) -> Path | None:
    path = REPO_ROOT / name
    return path if path.is_file() and not path.is_symlink() else None


def test_the_matcher_is_case_insensitive_and_survives_a_non_utf8_byte() -> None:
    assert names_old_path(OLD_PATH.encode())
    assert names_old_path(OLD_PATH.upper().encode())
    assert names_old_path(b"caf\xe9 https://github.com/" + OLD_PATH.title().encode())
    assert not names_old_path(b"caf\xe9 https://github.com/hey-sotto/sotto")


def test_every_allowed_file_still_names_the_old_path() -> None:
    stale = [
        name
        for name in sorted(ALLOWED)
        if (path := _readable(name)) is None or not names_old_path(path.read_bytes())
    ]
    assert not stale, f"drop these from ALLOWED, they no longer name the old path: {stale}"


def test_no_tracked_file_names_the_old_repo_path() -> None:
    offenders = [
        name
        for name in _tracked_files()
        if name not in ALLOWED
        and (path := _readable(name)) is not None
        and names_old_path(path.read_bytes())
    ]
    assert not offenders, f"old repo path still present in: {offenders}"
