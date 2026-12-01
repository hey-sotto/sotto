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


def test_no_tracked_file_names_the_old_repo_path() -> None:
    offenders: list[str] = []
    for name in _tracked_files():
        if name in ALLOWED:
            continue
        path = REPO_ROOT / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if OLD_PATH in text:
            offenders.append(name)
    assert not offenders, f"old repo path still present in: {offenders}"
