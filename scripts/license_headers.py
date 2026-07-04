#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Apply and verify per-file AGPL-3.0 license headers across the SOTTO tree.

SOTTO is licensed under the GNU AGPL-3.0 (see the LICENSE file at the repository
root). This tool stamps a short, SPDX-based header onto every first-party source
file so the license travels with each file when it is copied out of the tree.

The SPDX identifier matches the license declared in
``server/orchestrator/pyproject.toml`` (``AGPL-3.0-or-later``).

Usage:

    python scripts/license_headers.py --check   # fail if any target lacks a header
    python scripts/license_headers.py --apply   # add the header where missing

Discovery is driven by ``git ls-files``, so only tracked files are ever touched;
build outputs and vendored wrappers are left alone. The header is idempotent: a
file that already carries the SPDX marker is skipped, and shebang lines are kept
first so scripts stay executable.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

SPDX_IDENTIFIER = "AGPL-3.0-or-later"
COPYRIGHT = "Copyright (C) 2026 SOTTO contributors"
MARKER = "SPDX-License-Identifier"

# Extension to line-comment prefix for every language we stamp.
COMMENT_PREFIX: dict[str, str] = {
    ".py": "#",
    ".sh": "#",
    ".rs": "//",
    ".kt": "//",
    ".kts": "//",
    ".swift": "//",
}

# Tracked files that are not first-party authored source and should stay bare:
# wrapper scripts and other vendored tooling. Matched against the repo-relative
# POSIX path with ``Path.match``.
EXCLUDE_GLOBS: tuple[str, ...] = (
    "**/gradle/wrapper/*",
    "**/gradlew*",
)

# Only inspect the first few lines when deciding whether a header is present, so
# a stray SPDX mention deeper in a file cannot mask a missing header.
_MARKER_SCAN_LINES = 5


def _must_stay_first(line: str) -> bool:
    """Report whether a line has to remain the file's first line.

    Shebangs must lead so scripts stay executable, and SwiftPM reads the
    ``swift-tools-version`` directive only from the very first line of a
    ``Package.swift`` manifest. The header is inserted after such a line.

    Arguments:
        line: The first line of a source file.

    Returns:
        ``True`` if the header must go below this line rather than above it.
    """
    return line.startswith("#!") or "swift-tools-version" in line


def header_lines(prefix: str) -> list[str]:
    """Return the header as comment lines for the given comment prefix.

    Arguments:
        prefix: The line-comment token for the target language, such as ``#``
            or ``//``.

    Returns:
        The header rendered as a list of comment lines, without a trailing blank.
    """
    return [
        f"{prefix} SPDX-License-Identifier: {SPDX_IDENTIFIER}",
        f"{prefix} {COPYRIGHT}",
    ]


def has_header(text: str) -> bool:
    """Report whether the file text already carries the SPDX header.

    Arguments:
        text: The full contents of a source file.

    Returns:
        ``True`` if the SPDX marker appears near the top of the file.
    """
    return any(MARKER in line for line in text.splitlines()[:_MARKER_SCAN_LINES])


def apply_header(text: str, prefix: str) -> str:
    """Return the text with the header inserted, preserving any shebang.

    The operation is idempotent: text that already carries the marker is
    returned unchanged.

    Arguments:
        text: The full contents of a source file.
        prefix: The line-comment token for the target language.

    Returns:
        The file contents with the header block inserted at the top, below any
        leading line that must stay first (a shebang or a SwiftPM
        ``swift-tools-version`` directive).
    """
    if has_header(text):
        return text

    header = "\n".join(header_lines(prefix))
    lines = text.splitlines(keepends=True)

    if lines and _must_stay_first(lines[0]):
        first, rest = lines[0], "".join(lines[1:])
        if not first.endswith("\n"):
            first += "\n"
        spacer = "" if rest.startswith("\n") or rest == "" else "\n"
        return f"{first}{header}\n{spacer}{rest}"

    spacer = "" if text.startswith("\n") or text == "" else "\n"
    return f"{header}\n{spacer}{text}"


def _is_excluded(rel_path: str) -> bool:
    path = Path(rel_path)
    return any(path.match(pattern) for pattern in EXCLUDE_GLOBS)


def iter_targets(root: Path) -> list[Path]:
    """Return the tracked source files that should carry a header.

    Arguments:
        root: The repository root to enumerate from.

    Returns:
        Absolute paths of every tracked file whose extension is stamped and
        which is not excluded, sorted for deterministic ordering.
    """
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    )
    targets: list[Path] = []
    for rel_path in listing.stdout.splitlines():
        if not rel_path:
            continue
        if Path(rel_path).suffix not in COMMENT_PREFIX:
            continue
        if _is_excluded(rel_path):
            continue
        targets.append(root / rel_path)
    return sorted(targets)


def _repo_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(result.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    """Run the header tool over the repository.

    Arguments:
        argv: Command-line arguments, defaulting to ``sys.argv``.

    Returns:
        A process exit code: ``0`` on success, ``1`` if ``--check`` found files
        missing a header.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check", action="store_true", help="fail if any target lacks a header"
    )
    mode.add_argument(
        "--apply", action="store_true", help="add the header where missing"
    )
    args = parser.parse_args(argv)

    root = _repo_root()
    missing: list[Path] = []
    stamped: list[Path] = []

    for path in iter_targets(root):
        text = path.read_text(encoding="utf-8")
        if has_header(text):
            continue
        if args.check:
            missing.append(path)
            continue
        prefix = COMMENT_PREFIX[path.suffix]
        path.write_text(apply_header(text, prefix), encoding="utf-8")
        stamped.append(path)

    if args.check:
        if missing:
            print("Missing AGPL-3.0 header:", file=sys.stderr)
            for path in missing:
                print(f"  {path.relative_to(root).as_posix()}", file=sys.stderr)
            return 1
        print("All target files carry an AGPL-3.0 header.")
        return 0

    for path in stamped:
        print(f"stamped {path.relative_to(root).as_posix()}")
    print(f"Stamped {len(stamped)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
