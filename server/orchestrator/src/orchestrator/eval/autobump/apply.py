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
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from ...model.tags import sanitize_tag
from ..baseline import SUITE_VERSION, to_json
from ..types import EvalReport
from .pinsites import (
    COMPARISON_PATH,
    PinSiteError,
    find_pin_hits,
    refresh_published_state,
    rewrite_pin,
)
from .runner import Runner, minimal_environment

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


@dataclasses.dataclass(frozen=True)
class ApplyResult:
    """What applying a candidate did.

    Arguments:
        changed: Repo-relative paths that differ from the checkout's HEAD, sorted.
        rebuilt_recommended: The recommended model in the rebuilt comparison, if it built.
        build_error: The reason a rebuild step failed, or None.
        verified: True only when the allowlist, stale-pin and focused-test checks all passed.
        failure: The first check that failed, or None.
    """

    changed: list[str] = dataclasses.field(default_factory=list)
    rebuilt_recommended: str | None = None
    build_error: str | None = None
    verified: bool = False
    failure: str | None = None


class _ApplyError(Exception):
    """A problem that stops the apply step before or between commands."""


def baseline_path(tag: str) -> str:
    """Return the repo-relative baseline file for a model tag.

    Arguments:
        tag: The model tag.

    Returns:
        The path of the tag's report under the baselines directory.
    """
    return f"{BASELINES_DIR}/{sanitize_tag(tag)}.json"


def ALLOWED_PATHS(manifest: Mapping[str, int], models: Iterable[str] = ()) -> frozenset[str]:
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


def _tail(text: str) -> str:
    """Return the last part of command output, trimmed, for a message.

    Arguments:
        text: The command output.

    Returns:
        At most the last 2000 characters, stripped.
    """
    return text.strip()[-_TAIL:]


def _changed(root: Path, run: Runner, env: Mapping[str, str]) -> list[str]:
    """List tracked changes and untracked files in the work tree.

    Arguments:
        root: The repository root.
        run: The runner used for `git status`.
        env: The child environment.

    Returns:
        Sorted repo-relative paths. A rename or copy counts its new path only.

    Raises:
        RuntimeError: If `git status` fails.
    """
    result = run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], root, env)
    if result.returncode != 0:
        raise RuntimeError(f"git status failed: {_tail(result.output)}")
    paths: list[str] = []
    skip_next = False
    for entry in result.output.split("\0"):
        if skip_next:  # the source half of a rename or copy
            skip_next = False
            continue
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC" or entry[1] in "RC":
            skip_next = True
    return sorted(paths)


def _is_bytes(value: object) -> bool:
    """Tell whether a JSON value is a valid byte count.

    Arguments:
        value: A parsed JSON value.

    Returns:
        True for a non-negative integer that is not a bool.
    """
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _read_memory(root: Path) -> dict[str, int]:
    """Read the existing reference peaks from `memory.json` for merging.

    An absent file, an empty object, or an object without `models` is the valid seed case and
    gives no entries. Anything else that is not a well-formed memory file fails.

    Arguments:
        root: The repository root.

    Returns:
        Model tag to reference peak bytes.

    Raises:
        _ApplyError: If the file exists but is unreadable, not valid JSON, or malformed.
    """
    path = root / MEMORY_PATH
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _ApplyError(f"{MEMORY_PATH} is unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise _ApplyError(f"{MEMORY_PATH} is malformed: not a JSON object")
    models = data.get("models", {})
    if not isinstance(models, dict) or not all(_is_bytes(v) for v in models.values()):
        raise _ApplyError(f"{MEMORY_PATH} is malformed: models must map tags to byte counts")
    return dict(models)


def _recommended(root: Path) -> str | None:
    """Read the recommended model from the rebuilt `comparison.json`.

    Arguments:
        root: The repository root.

    Returns:
        The tag, or None when the file is missing or unreadable.
    """
    try:
        data = json.loads((root / COMPARISON_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("recommended") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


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

    Nothing is raised for a failing command, an unreadable file or a bad `memory.json`; each is
    reported in the result and the checkout is left as it stands for inspection. A malformed
    `memory.json` is caught before anything is written.

    Arguments:
        root: The repository root (a clean git work tree on `main`).
        version: The candidate Ollama version.
        reports: Measured reports keyed by model tag.
        peaks: Measured peak footprint in bytes keyed by model tag.
        manifest: The pin-site manifest.
        run: The runner used for every command.
        python: The command prefix that starts the orchestrator's interpreter.
        env: The child environment, or None for `minimal_environment()` (PATH, HOME, LANG
            and UV variables only; no other secrets reach a child).

    Returns:
        The `ApplyResult`; `verified` is True only when every check passed.
    """
    child_env = dict(minimal_environment() if env is None else env)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    orch = root / ORCHESTRATOR_DIR

    def fail(
        failure: str, *, build_error: str | None = None, recommended: str | None = None
    ) -> ApplyResult:
        try:
            changed = _changed(root, run, child_env)
        except RuntimeError:
            changed = []
        return ApplyResult(changed, recommended, build_error, False, failure)

    def step(name: str, argv: Sequence[str]) -> ApplyResult | None:
        result = run(argv, orch, child_env)
        if result.returncode == 0:
            return None
        error = f"{name} failed: {_tail(result.output)}"
        return fail(error, build_error=error, recommended=_recommended(root))

    try:
        previous_peaks = _read_memory(root)
        comparison = json.loads((root / COMPARISON_PATH).read_text(encoding="utf-8"))
        old_pin = comparison["pinned_engine"]
        label = f"reference:mini-ollama-{version}"
        for tag, report in reports.items():
            stamped = dataclasses.replace(report, host_label=label)
            (root / baseline_path(tag)).write_text(to_json(stamped), encoding="utf-8")
    except _ApplyError as exc:
        return fail(str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return fail(f"could not prepare the checkout: {exc}")
    try:
        rewrite_pin(root, old_pin, version, dict(manifest))
    except (PinSiteError, ValueError, OSError) as exc:
        return fail(f"pin rewrite failed: {exc}")

    build = step("comparison build", [*python, "-m", "orchestrator.eval.comparison_build"])
    if build is not None:
        return dataclasses.replace(build, rebuilt_recommended=None)
    try:
        refresh_published_state(root)
    except (ValueError, OSError) as exc:
        error = f"published state refresh failed: {exc}"
        return fail(error, build_error=error, recommended=_recommended(root))
    measured = [str(root / baseline_path(tag)) for tag in sorted(reports)]
    for name, argv in (
        ("verdict restamp", [*python, str(root / CONVERT_SCRIPT), *measured]),
        (
            "page generation",
            [*python, "-m", "orchestrator.eval.pagegen", "--out-dir", str(root / "docs")],
        ),
    ):
        failed = step(name, argv)
        if failed is not None:
            return failed
    try:
        merged = {**previous_peaks, **peaks}
        payload = {"engine": version, "models": dict(sorted(merged.items()))}
        (root / MEMORY_PATH).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        return fail(f"could not write {MEMORY_PATH}: {exc}", recommended=_recommended(root))

    recommended = _recommended(root)
    try:
        changed = _changed(root, run, child_env)
    except RuntimeError as exc:
        return ApplyResult([], recommended, None, False, str(exc))

    def verdict(failure: str | None) -> ApplyResult:
        return ApplyResult(changed, recommended, None, failure is None, failure)

    stray = sorted(set(changed) - ALLOWED_PATHS(manifest, reports))
    if stray:
        return verdict(f"changed outside the allowlist: {stray}")
    try:
        stale = find_pin_hits(root, old_pin) if old_pin != version else {}
    except (RuntimeError, OSError) as exc:
        return verdict(f"could not scan for the old pin: {exc}")
    if stale:
        return verdict(f"stale pin {old_pin} left in: {sorted(stale)}")
    tests = run(
        [*python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *FOCUSED_TESTS],
        orch,
        child_env,
    )
    if tests.returncode != 0:
        return verdict(f"focused eval tests failed: {_tail(tests.output)}")
    return verdict(None)
