# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pin-site helpers for the engine autobump (#53).

This holds the generated "published state" block in `eval/CLAUDE.md` (written only from
`comparison.json`, so a pin bump rewrites it instead of a person editing prose) and the scan that
finds every tracked place the pin version is written.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

BLOCK_START = "<!-- autobump:published-state -->"
BLOCK_END = "<!-- /autobump:published-state -->"


def _join(items: list[str]) -> str:
    """Join items as a plain English list (`a`, `a and b`, `a, b and c`)."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _version_key(version: str) -> tuple[tuple[int, str], ...]:
    """Sort key that orders dotted versions numerically (0.32.5 before 0.32.14)."""
    return tuple((int(part), "") if part.isdigit() else (-1, part) for part in version.split("."))


def _plural(count: int, singular: str, plural: str) -> str:
    return singular if count == 1 else plural


def render_published_state(comparison: dict[str, Any]) -> str:
    """Render the published-state block body from a parsed `comparison.json`.

    A row with a null `engine_version` counts as off the pin and is named "unknown engines".

    Arguments:
        comparison: The parsed comparison artifact (`pinned_engine`, `recommended`, `rows`).

    Returns:
        The text that sits between the block markers, including its leading and trailing
        newline.
    """
    pin = comparison["pinned_engine"]
    rows = comparison["rows"]
    on_pin = [f"`{r['model_tag']}`" for r in rows if r.get("engine_version") == pin]
    off = [r for r in rows if r.get("engine_version") != pin]
    engines = sorted(
        {r["engine_version"] for r in off if r.get("engine_version")}, key=_version_key
    )
    if any(not r.get("engine_version") for r in off):
        engines.append("unknown engines")
    count = len(rows)
    text = f"- Published state: {count} {_plural(count, 'model', 'models')}. "
    if on_pin:
        n = len(on_pin)
        text += (
            f"{n} ({_join(on_pin)}) {_plural(n, 'is', 'are')} measured on the pinned Ollama {pin}."
        )
    else:
        text += f"None are measured on the pinned Ollama {pin}."
    if off:
        n = len(off)
        where = f" on {_join(engines)}" if engines else ""
        text += (
            f" The other {n} {_plural(n, 'stays', 'stay')} as "
            f"{_plural(n, 'a historical measurement', 'historical measurements')}{where}, "
            f'shown with an "off" engine stamp, and cannot be recommended until measured '
            "again on the pin."
        )
    text += f" The recommended model is `{comparison['recommended']}`."
    return f"\n{text}\n"


def replace_block(text: str, body: str) -> str:
    """Swap the text between the published-state markers for `body`.

    Arguments:
        text: The full file text.
        body: The new content between the markers.

    Returns:
        The file text with the block replaced.

    Raises:
        ValueError: If the start marker is missing, or no end marker follows it.
    """
    start = text.find(BLOCK_START)
    if start < 0:
        raise ValueError("published-state start marker not found")
    end = text.find(BLOCK_END, start + len(BLOCK_START))
    if end < 0:
        raise ValueError("published-state end marker not found after the start marker")
    return text[: start + len(BLOCK_START)] + body + text[end:]


# Paths where the pin literal may appear without being a manifest site.
EXEMPT_PATHSPECS: tuple[str, ...] = (
    # Measured baselines and the comparison artifact record the engine they ran on.
    "server/orchestrator/eval/baselines",
    "server/orchestrator/eval/comparison",
    # Generated evaluation pages.
    "docs/evaluations*.html",
    # History and planning documents are not edit sites.
    "CHANGELOG.md",
    "roadmap/",
    "docs/superpowers/",
    # The anchor legitimately lags the pin; memory.json is rewritten by the apply step itself.
    "server/orchestrator/eval/autobump/anchor.json",
    "server/orchestrator/eval/autobump/memory.json",
    # Recorded test fixtures may carry version strings.
    "server/orchestrator/tests/eval/autobump/fixtures",
)


def load_manifest(path: Path) -> dict[str, int]:
    """Read the pin-site manifest.

    Arguments:
        path: The `pin_sites.json` file.

    Returns:
        Repo-relative file path to the expected number of pin occurrences in it.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(file): int(count) for file, count in data.items()}


def find_pin_hits(root: Path, pin: str) -> dict[str, int]:
    """Count the occurrences of the pin literal in every tracked file outside the exempt paths.

    Arguments:
        root: The repository root (a git work tree).
        pin: The engine version string to look for.

    Returns:
        Repo-relative file path to the number of pin occurrences in it (a line holding
        the pin twice counts twice, matching an exact-string replace).
    """
    result = subprocess.run(
        [
            "git",
            "grep",
            "-l",
            "-z",
            "-F",
            "-e",
            pin,
            "--",
            ".",
            *(f":(exclude){spec}" for spec in EXEMPT_PATHSPECS),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"git grep failed: {result.stderr.strip()}")
    hits: dict[str, int] = {}
    for file in result.stdout.split("\0"):
        if file:
            hits[file] = (root / file).read_text(encoding="utf-8").count(pin)
    return dict(sorted(hits.items()))
