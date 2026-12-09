# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Apply a measured candidate to a clean checkout and verify it offline (#53).

This is spec section 7 steps 2 to 6: write the measured baselines, rewrite the pin, rebuild the
comparison and the generated pages, update `memory.json`, then check that the diff stays inside the
allowlist, that no stale pin is left, and that the focused eval tests pass. Nothing here pushes.
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ...model.tags import sanitize_tag
from ..baseline import SUITE_VERSION, to_json
from ..types import EvalReport
from .anchor import AnchorError, load_memory
from .pinsites import (
    COMPARISON_PATH,
    PinSiteError,
    find_pin_hits,
    refresh_published_state,
    rewrite_pin,
)
from .runner import Runner

BASELINES_DIR = f"server/orchestrator/eval/baselines/{SUITE_VERSION}"
MEMORY_PATH = "server/orchestrator/eval/autobump/memory.json"
PAGES = ("docs/evaluations.html", "docs/evaluations-methodology.html")
CONVERT_SCRIPT = "scripts/eval_convert_reports.py"
ORCHESTRATOR_DIR = "server/orchestrator"
FOCUSED_TESTS = (
    "tests/eval/pagegen/test_drift.py",
    "tests/eval/test_comparison_artifact.py",
    "tests/eval/test_baseline_artifacts.py",
    "tests/eval/test_verdict.py",
    "tests/eval/test_comparison_build.py",
)
_TAIL = 2000


@dataclass(frozen=True)
class ApplyResult:
    """What applying a candidate did.

    Arguments:
        changed: Repo-relative paths that differ from the checkout's HEAD, sorted.
        rebuilt_recommended: The recommended model in the rebuilt comparison, if it built.
        build_error: The reason a rebuild step failed, or None.
        verified: True only when the allowlist, stale-pin and focused-test checks all passed.
        failure: The first check that failed, or None.
    """

    changed: list[str] = field(default_factory=list)
    rebuilt_recommended: str | None = None
    build_error: str | None = None
    verified: bool = False
    failure: str | None = None


def baseline_path(tag: str) -> str:
    """Return the repo-relative baseline file for a model tag.

    Arguments:
        tag: The model tag.

    Returns:
        The path of the tag's report under the baselines directory.
    """
    return f"{BASELINES_DIR}/{sanitize_tag(tag)}.json"


def allowed_paths(manifest: Mapping[str, int], models: Iterable[str] = ()) -> frozenset[str]:
    """List every path an autobump PR may change.

    Arguments:
        manifest: The pin-site manifest (repo-relative path to occurrence count).
        models: Tags of the models that were measured.

    Returns:
        The baselines of the measured models, `comparison.json`, both generated pages, the
        manifest sites and `memory.json`.
    """
    return frozenset(
        {
            *(baseline_path(tag) for tag in models),
            COMPARISON_PATH,
            *PAGES,
            *manifest,
            MEMORY_PATH,
        }
    )


ALLOWED_PATHS = allowed_paths


def _tail(text: str) -> str:
    return text.strip()[-_TAIL:]


def _changed(root: Path, run: Runner, env: Mapping[str, str]) -> list[str]:
    """List tracked changes and untracked files in the work tree, as repo-relative paths."""
    result = run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], root, env)
    if result.returncode != 0:
        raise RuntimeError(f"git status failed: {_tail(result.output)}")
    paths: list[str] = []
    entries = result.output.split("\0")
    skip_next = False
    for entry in entries:
        if skip_next:  # the source half of a rename
            skip_next = False
            continue
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":
            skip_next = True
    return sorted(paths)


def _write_memory(root: Path, version: str, peaks: Mapping[str, int]) -> None:
    path = root / MEMORY_PATH
    try:
        existing = load_memory(path) if path.is_file() else {}
    except AnchorError:
        existing = {}
    models = {**existing, **peaks}
    payload = {"engine": version, "models": dict(sorted(models.items()))}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def apply_candidate(
    root: Path,
    *,
    version: str,
    reports: Mapping[str, EvalReport],
    peaks: Mapping[str, int],
    manifest: Mapping[str, int],
    run: Runner,
    python: Sequence[str] = ("uv", "run", "python"),
    env: Mapping[str, str] | None = None,
) -> ApplyResult:
    """Apply a measured candidate to a clean checkout and verify it offline.

    A failing command never raises; it is reported in the result and the checkout is left
    as it stands for inspection.

    Arguments:
        root: The repository root (a clean git work tree on `main`).
        version: The candidate Ollama version.
        reports: Measured reports keyed by model tag.
        peaks: Measured peak footprint in bytes keyed by model tag.
        manifest: The pin-site manifest.
        run: The runner used for every command.
        python: The command prefix that starts the orchestrator's interpreter.
        env: The child environment, or None for a copy of this process's.

    Returns:
        The `ApplyResult`; `verified` is True only when every check passed.
    """
    child_env = dict(os.environ if env is None else env)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    orch = root / ORCHESTRATOR_DIR
    label = f"reference:mini-ollama-{version}"

    def fail(failure: str, *, build_error: str | None = None) -> ApplyResult:
        try:
            changed = _changed(root, run, child_env)
        except RuntimeError:
            changed = []
        return ApplyResult(changed, None, build_error, False, failure)

    old_pin = json.loads((root / COMPARISON_PATH).read_text(encoding="utf-8"))["pinned_engine"]
    for tag, report in reports.items():
        stamped = dataclasses.replace(report, host_label=label)
        (root / baseline_path(tag)).write_text(to_json(stamped), encoding="utf-8")
    try:
        rewrite_pin(root, old_pin, version, dict(manifest))
    except (PinSiteError, ValueError) as exc:
        return fail(f"pin rewrite failed: {exc}")

    steps = [
        ("comparison build", [*python, "-m", "orchestrator.eval.comparison_build"]),
    ]
    for name, argv in steps:
        result = run(argv, orch, child_env)
        if result.returncode != 0:
            error = f"{name} failed: {_tail(result.output)}"
            return fail(error, build_error=error)
    try:
        refresh_published_state(root)
    except (ValueError, OSError) as exc:
        error = f"published state refresh failed: {exc}"
        return fail(error, build_error=error)
    measured_files = [str(root / baseline_path(tag)) for tag in sorted(reports)]
    later = [
        (
            "verdict restamp",
            [*python, str(root / CONVERT_SCRIPT), *measured_files],
        ),
        (
            "page generation",
            [*python, "-m", "orchestrator.eval.pagegen", "--out-dir", str(root / "docs")],
        ),
    ]
    for name, argv in later:
        result = run(argv, orch, child_env)
        if result.returncode != 0:
            error = f"{name} failed: {_tail(result.output)}"
            return fail(error, build_error=error)
    _write_memory(root, version, peaks)

    recommended = _recommended(root)
    changed = _changed(root, run, child_env)
    stray = sorted(set(changed) - allowed_paths(manifest, reports))
    if stray:
        return ApplyResult(
            changed, recommended, None, False, f"changed outside the allowlist: {stray}"
        )
    stale = find_pin_hits(root, old_pin) if old_pin != version else {}
    if stale:
        return ApplyResult(
            changed, recommended, None, False, f"stale pin {old_pin} left in: {sorted(stale)}"
        )
    tests = run(
        [*python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *FOCUSED_TESTS],
        orch,
        child_env,
    )
    if tests.returncode != 0:
        return ApplyResult(
            changed, recommended, None, False, f"focused eval tests failed: {_tail(tests.output)}"
        )
    return ApplyResult(changed, recommended, None, True, None)


def _recommended(root: Path) -> str | None:
    try:
        data = json.loads((root / COMPARISON_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("recommended")
    return value if isinstance(value, str) else None
