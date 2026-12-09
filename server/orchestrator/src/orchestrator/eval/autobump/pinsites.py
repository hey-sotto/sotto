# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pin-site helpers for the engine autobump (#53).

This holds the generated "published state" block in `eval/CLAUDE.md` (written only from
`comparison.json`, so a pin bump rewrites it instead of a person editing prose) and the scan that
finds every tracked place the pin version is written.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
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


# A file can fence off text that quotes a pin as a recorded fact (a release it was checked
# against). Lines between these markers are skipped by `find_pin_hits` and `rewrite_pin`; any pin
# literal outside them is still tracked.
SCAN_OFF = b"<!-- pin-scan: off -->"
SCAN_ON = b"<!-- pin-scan: on -->"
_OFF_REGION = re.compile(re.escape(SCAN_OFF) + rb".*?" + re.escape(SCAN_ON), re.DOTALL)


def _check_markers(text: bytes) -> None:
    """Refuse a file whose pin-scan markers are unbalanced (an `off` that never turns `on`)."""
    if text.count(SCAN_OFF) != text.count(SCAN_ON) or text.count(SCAN_OFF) != len(
        _OFF_REGION.findall(text)
    ):
        raise PinSiteError("unbalanced pin-scan markers")


def scan_text(text: bytes) -> bytes:
    """Return the file text with every pin-scan off region removed.

    Arguments:
        text: The file bytes.

    Returns:
        The text the pin scan and the rewrite see.

    Raises:
        PinSiteError: If the markers are unbalanced.
    """
    _check_markers(text)
    return _OFF_REGION.sub(b"", text)


def _replace_outside(text: bytes, old: bytes, new: bytes) -> bytes:
    """Replace `old` with `new` everywhere except inside pin-scan off regions."""
    _check_markers(text)
    parts: list[bytes] = []
    last = 0
    for match in _OFF_REGION.finditer(text):
        parts.append(text[last : match.start()].replace(old, new))
        parts.append(match.group(0))
        last = match.end()
    parts.append(text[last:].replace(old, new))
    return b"".join(parts)


def load_manifest(path: Path) -> dict[str, int]:
    """Read the pin-site manifest.

    Arguments:
        path: The `pin_sites.json` file.

    Returns:
        Repo-relative file path to the expected number of pin occurrences in it.

    Raises:
        PinSiteError: If an expected count is below 1.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    manifest = {str(file): int(count) for file, count in data.items()}
    for file, count in manifest.items():
        if count < 1:
            raise PinSiteError(f"{file}: expected count must be at least 1, got {count}")
    return manifest


def find_pin_hits(root: Path, pin: str) -> dict[str, int]:
    """Count the occurrences of the pin literal in every tracked file outside the exempt paths.

    Arguments:
        root: The repository root (a git work tree).
        pin: The engine version string to look for.

    Returns:
        Repo-relative file path to the number of pin occurrences in it (a line holding
        the pin twice counts twice, matching an exact-string replace). Files are read as
        bytes, so a non-UTF-8 file cannot raise. Text between pin-scan markers is not counted.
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
            count = scan_text((root / file).read_bytes()).count(pin.encode("utf-8"))
            if count:
                hits[file] = count
    return dict(sorted(hits.items()))


class PinSiteError(Exception):
    """A manifest site does not hold the expected pin occurrences."""


# Repo-relative locations of the comparison artifact and the guide that holds the block.
COMPARISON_PATH = "server/orchestrator/eval/comparison/v1/comparison.json"
GUIDE_PATH = "server/orchestrator/src/orchestrator/eval/CLAUDE.md"


def _site_state(text: bytes, old: bytes, new: bytes, expected: int) -> str | None:
    """Classify one file as `"todo"` (holds the old pin), `"done"` (holds the new one) or None.

    When one pin contains the other (`1.2` and `1.21`) a raw count is ambiguous, so the
    longer pin is counted first and removed before the shorter one is looked for. A file that
    already holds the new pin is therefore never mistaken for one that still needs the rewrite.
    """
    if old in new:
        if text.count(new) == 0 and text.count(old) == expected:
            return "todo"
        if text.count(new) == expected and text.replace(new, b"").count(old) == 0:
            return "done"
        return None
    if new in old:
        if text.count(old) == expected and text.replace(old, b"").count(new) == 0:
            return "todo"
        if text.count(new) == expected and text.count(old) == 0:
            return "done"
        return None
    if text.count(old) == expected and text.count(new) == 0:
        return "todo"
    if text.count(new) == expected and text.count(old) == 0:
        return "done"
    return None


def _resolve_site(root: Path, file: str) -> Path:
    """Resolve a manifest key inside `root`, refusing absolute, `..` and symlink escapes."""
    base = root.resolve()
    path = (base / file).resolve()
    if Path(file).is_absolute() or not path.is_relative_to(base):
        raise PinSiteError(f"{file}: pin site is outside the repository root")
    return path


def rewrite_pin(root: Path, old: str, new: str, manifest: dict[str, int]) -> list[str]:
    """Replace the old pin with the new one at every manifest site, all or nothing.

    Every file is checked first. The rewrite is idempotent: when every site already holds
    the new pin exactly the manifest count of times and none holds the old one, nothing is
    written and the result is empty. A mixed tree, a missing file, a count mismatch or a
    manifest key outside `root` raises and writes nothing. Files are handled as bytes, so line
    endings survive. New contents are staged as temp files beside their targets and then
    swapped in with `os.replace`; a failure while staging removes every temp file and leaves
    the tree untouched. A failure during the swap itself (very unlikely) can leave a partial
    tree, which a git reset repairs.

    When one pin contains the other, a file counts as already done only if the new pin
    appears the expected number of times and the old pin appears nowhere outside those.

    Arguments:
        root: The repository root.
        old: The pin version currently written at the sites.
        new: The pin version to write.
        manifest: Repo-relative file path to the expected number of `old` occurrences.

    Returns:
        The repo-relative paths that changed (empty when `old` equals `new` or the tree is
        already rewritten).

    Raises:
        PinSiteError: If a manifest key escapes `root`, a file is missing, a count is below 1,
            two keys name the same file, or the sites are neither all old nor all new.
    """
    if old == new:
        return []
    old_b, new_b = old.encode("utf-8"), new.encode("utf-8")
    texts: dict[str, bytes] = {}
    states: dict[str, str] = {}
    paths: dict[str, Path] = {}
    seen: dict[Path, str] = {}
    for file, expected in manifest.items():
        if expected < 1:
            raise PinSiteError(f"{file}: expected count must be at least 1, got {expected}")
        path = _resolve_site(root, file)
        if path in seen:
            raise PinSiteError(f"{file}: resolves to the same file as {seen[path]}")
        seen[path] = file
        if not path.is_file():
            raise PinSiteError(f"{file}: pin site file is missing")
        try:
            text = path.read_bytes()
        except OSError as exc:
            raise PinSiteError(f"{file}: cannot read pin site: {exc}") from exc
        try:
            seen_text = scan_text(text)
        except PinSiteError as exc:
            raise PinSiteError(f"{file}: {exc}") from exc
        state = _site_state(seen_text, old_b, new_b, expected)
        if state is None:
            raise PinSiteError(
                f"{file}: expected {expected} occurrences of {old} (or of {new} once rewritten), "
                f"found {seen_text.count(old_b)} and {seen_text.count(new_b)}"
            )
        paths[file], texts[file], states[file] = path, text, state
    if set(states.values()) <= {"done"}:
        return []
    if "done" in states.values():
        done = sorted(f for f, st in states.items() if st == "done")
        raise PinSiteError(f"mixed pin sites: {', '.join(done)} already hold {new}")
    staged: dict[str, Path] = {}
    try:
        for file, text in texts.items():
            fd, tmp = tempfile.mkstemp(dir=paths[file].parent, prefix=".pin-", suffix=".tmp")
            staged[file] = Path(tmp)
            try:
                handle = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with handle:
                handle.write(_replace_outside(text, old_b, new_b))
            shutil.copymode(paths[file], tmp)
    except OSError as exc:
        for tmp_path in staged.values():
            tmp_path.unlink(missing_ok=True)
        raise PinSiteError(f"cannot stage the rewrite: {exc}") from exc
    except BaseException:
        for tmp_path in staged.values():
            tmp_path.unlink(missing_ok=True)
        raise
    try:
        for file, tmp_path in staged.items():
            os.replace(tmp_path, paths[file])
    finally:
        # Anything not swapped in (a failure partway) must not be left behind.
        for tmp_path in staged.values():
            tmp_path.unlink(missing_ok=True)
    return sorted(staged)


def refresh_published_state(root: Path) -> None:
    """Rewrite the generated published-state block from the rebuilt `comparison.json`.

    Run this after `comparison.json` has been rebuilt. The guide is only written once the
    new text is built, so a missing marker or file leaves it untouched.

    Arguments:
        root: The repository root.

    Raises:
        ValueError: If the guide lacks the block markers.
        FileNotFoundError: If `comparison.json` or the guide is missing.
    """
    comparison = json.loads((root / COMPARISON_PATH).read_bytes().decode("utf-8"))
    guide = root / GUIDE_PATH
    text = replace_block(guide.read_bytes().decode("utf-8"), render_published_state(comparison))
    guide.write_bytes(text.encode("utf-8"))
