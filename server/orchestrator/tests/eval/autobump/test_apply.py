# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Candidate application and offline verification (#53).

Each test works on a throwaway git repo holding only what the build and the five focused tests
need, copied from the tracked files. The child processes run with the current interpreter, a
scratch HOME and PYTHONPATH pointing at the copy, so nothing reads or writes the real checkout.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from orchestrator.eval.autobump.anchor import load_memory
from orchestrator.eval.autobump.apply import (
    ALLOWED_PATHS,
    FOCUSED_TESTS,
    MEMORY_PATH,
    apply_candidate,
    baseline_path,
)
from orchestrator.eval.autobump.config import weekly_models
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH, find_pin_hits, load_manifest
from orchestrator.eval.autobump.runner import Runner, RunResult, SubprocessRunner
from orchestrator.eval.baseline import from_json
from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.types import EvalReport

REPO = Path(__file__).resolve().parents[5]
MANIFEST_PATH = "server/orchestrator/eval/autobump/pin_sites.json"
COPY_PREFIXES = (
    "server/orchestrator/src/",
    "server/orchestrator/eval/baselines/",
    "server/orchestrator/eval/comparison/",
    "server/orchestrator/eval/autobump/",
    "server/orchestrator/eval/judging/",
    "server/orchestrator/tests/conftest.py",
    "server/orchestrator/tests/__init__.py",
    "server/orchestrator/tests/eval/__init__.py",
    "server/orchestrator/tests/eval/conftest.py",
    "server/orchestrator/tests/eval/pagegen/",
    "server/orchestrator/pyproject.toml",
    "scripts/eval_convert_reports.py",
    "scripts/prompt_notes_tune.py",
    "scripts/README-prompt-notes.md",
    "docs/evaluations",
    ".gitignore",
    "CLAUDE.md",
    "deploy/CLAUDE.md",
)
COPY_EXACT = {f"server/orchestrator/{test}" for test in FOCUSED_TESTS}


def _bump_patch(version: str) -> str:
    head, patch = version.rsplit(".", 1)
    return f"{head}.{int(patch) + 1}"


CANDIDATE = _bump_patch(PINNED_ENGINE)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A clean one-commit git repo with the files the apply step and focused tests need."""
    root = tmp_path_factory.mktemp("apply-template")
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    for rel in filter(None, listed):
        if rel in COPY_EXACT or rel.startswith(COPY_PREFIXES):
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, dest)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


@pytest.fixture
def checkout(template: Path, tmp_path: Path) -> Path:
    """A fresh copy of the template repo for one test."""
    dest = tmp_path / "checkout"
    shutil.copytree(template, dest, symlinks=True)
    return dest


@pytest.fixture
def child_env(checkout: Path, tmp_path: Path) -> dict[str, str]:
    """A scratch environment: own HOME, PYTHONPATH on the copy, no inherited secrets."""
    home = tmp_path / "home"
    home.mkdir()
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "PYTHONPATH": str(checkout / "server/orchestrator/src"),
        "UV_OFFLINE": "1",
    }


class _SkipPytest:
    """Wrap a runner and pretend the focused tests passed (the real run has its own test)."""

    def __init__(self, inner: Runner) -> None:
        self.inner = inner
        self.calls: list[list[str]] = []

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        self.calls.append(list(argv))
        if "pytest" in argv:
            return RunResult(0, "stubbed")
        return self.inner(argv, cwd, env)


def _candidate(checkout: Path) -> tuple[dict[str, EvalReport], dict[str, int], dict[str, int]]:
    comparison = json.loads((checkout / COMPARISON_PATH).read_text())
    tags = weekly_models(comparison)
    reports = {
        tag: from_json((checkout / baseline_path(tag)).read_text(encoding="utf-8")) for tag in tags
    }
    peaks = {tag: 1_000_000_000 + i for i, tag in enumerate(tags)}
    manifest = load_manifest(checkout / MANIFEST_PATH)
    return reports, peaks, manifest


def _apply(checkout: Path, env: dict[str, str], run: Runner) -> tuple[object, dict, dict]:
    reports, peaks, manifest = _candidate(checkout)
    result = _apply_with(checkout, env, run, reports, peaks, manifest)
    return result, peaks, manifest


def _apply_with(checkout, env, run, reports, peaks, manifest):  # type: ignore[no-untyped-def]
    return apply_candidate(
        checkout,
        version=CANDIDATE,
        reports=reports,
        peaks=peaks,
        manifest=manifest,
        run=run,
        python=(sys.executable,),
        env=env,
    )


def test_changed_set_equals_allowlist(checkout: Path, child_env: dict[str, str]) -> None:
    run = _SkipPytest(SubprocessRunner(timeout=300))
    result, _peaks, manifest = _apply(checkout, child_env, run)
    reports, _, _ = _candidate(checkout)
    assert result.build_error is None, result.failure
    assert result.verified, result.failure
    assert set(result.changed) == set(ALLOWED_PATHS(manifest, reports))
    assert result.rebuilt_recommended is not None


def test_no_stale_pin_outside_exempt_paths(checkout: Path, child_env: dict[str, str]) -> None:
    run = _SkipPytest(SubprocessRunner(timeout=300))
    result, _peaks, _manifest = _apply(checkout, child_env, run)
    assert result.verified, result.failure
    assert find_pin_hits(checkout, PINNED_ENGINE) == {}
    comparison = json.loads((checkout / COMPARISON_PATH).read_text())
    assert comparison["pinned_engine"] == CANDIDATE


def test_results_pass_the_five_focused_tests(checkout: Path, child_env: dict[str, str]) -> None:
    runner = SubprocessRunner(timeout=900)
    result, _peaks, _manifest = _apply(checkout, child_env, runner)
    assert result.failure is None, result.failure
    assert result.verified


def test_stray_edit_outside_allowlist_fails_verification(
    checkout: Path, child_env: dict[str, str]
) -> None:
    inner = SubprocessRunner(timeout=300)

    def sneaky(argv, cwd=None, env=None):  # type: ignore[no-untyped-def]
        out = inner(argv, cwd, env)
        if "orchestrator.eval.pagegen" in argv:
            (checkout / "README.md").write_text("stray\n")
        if "pytest" in argv:
            return RunResult(0, "stubbed")
        return out

    result, _peaks, _manifest = _apply(checkout, child_env, sneaky)
    assert not result.verified
    assert result.failure is not None
    assert "README.md" in result.failure


def test_build_failure_is_reported_not_raised(checkout: Path, child_env: dict[str, str]) -> None:
    inner = SubprocessRunner(timeout=300)

    def broken(argv, cwd=None, env=None):  # type: ignore[no-untyped-def]
        if "orchestrator.eval.comparison_build" in argv:
            return RunResult(1, "boom: no model can be recommended")
        return inner(argv, cwd, env)

    result, _peaks, _manifest = _apply(checkout, child_env, broken)
    assert not result.verified
    assert result.build_error is not None
    assert "boom" in result.build_error
    assert result.rebuilt_recommended is None


def test_empty_memory_json_is_seeded_with_every_measured_peak(
    checkout: Path, child_env: dict[str, str]
) -> None:
    assert load_memory(checkout / MEMORY_PATH) == {}
    run = _SkipPytest(SubprocessRunner(timeout=300))
    result, peaks, _manifest = _apply(checkout, child_env, run)
    assert result.verified, result.failure
    memory = json.loads((checkout / MEMORY_PATH).read_text())
    assert memory["engine"] == CANDIDATE
    assert memory["models"] == peaks
    assert load_memory(checkout / MEMORY_PATH) == peaks


def test_subprocess_runner_reports_timeout_and_missing_program(tmp_path: Path) -> None:
    runner = SubprocessRunner(timeout=0.5)
    slow = runner([sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, {"PATH": ""})
    assert slow.returncode == 124
    missing = runner(["definitely-not-a-program"], tmp_path, {"PATH": ""})
    assert missing.returncode == 127
