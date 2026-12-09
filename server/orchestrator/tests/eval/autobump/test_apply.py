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
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from orchestrator.eval.autobump.anchor import load_memory
from orchestrator.eval.autobump.apply import (
    ALLOWED_PATHS,
    BASELINES_DIR,
    FOCUSED_TESTS,
    MEMORY_PATH,
    ApplyResult,
    _changed,
    apply_candidate,
    baseline_path,
)
from orchestrator.eval.autobump.config import weekly_models
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH, find_pin_hits, load_manifest
from orchestrator.eval.autobump.runner import (
    Runner,
    RunResult,
    SubprocessRunner,
    minimal_environment,
)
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
    "docs/evaluations.html",
    "docs/evaluations-methodology.html",
    ".gitignore",
    "CLAUDE.md",
    "deploy/CLAUDE.md",
)
COPY_EXACT = {f"server/orchestrator/{test}" for test in FOCUSED_TESTS}


def _bump_patch(version: str) -> str:
    head, patch = version.rsplit(".", 1)
    return f"{head}.{int(patch) + 1}"


CANDIDATE = _bump_patch(PINNED_ENGINE)


def _git_env(home: Path) -> dict[str, str]:
    """Return an environment for git with no global or system config and a fixed author."""
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }


def _git(cwd: Path, *args: str) -> None:
    """Run git in `cwd` under `_git_env` (never the real HOME or git config)."""
    subprocess.run(["git", *args], cwd=cwd, env=_git_env(cwd), check=True, capture_output=True)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A clean one-commit git repo with the files the apply step and focused tests need."""
    root = tmp_path_factory.mktemp("apply-template")
    listed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO,
        env=_git_env(root),
        capture_output=True,
        text=True,
        check=True,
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


class _Wrapped:
    """A runner over the real one with three hooks.

    Arguments:
        stub_pytest: Pretend the focused tests passed (the real run has its own test).
        override: Return a result for an argv to replace the command, or None to run it.
        after: Called with the argv once the real command has run.
    """

    def __init__(
        self,
        *,
        stub_pytest: bool = True,
        override: Callable[[Sequence[str]], RunResult | None] | None = None,
        after: Callable[[Sequence[str]], None] | None = None,
    ) -> None:
        self.inner = SubprocessRunner(timeout=300)
        self.stub_pytest = stub_pytest
        self.override = override
        self.after = after

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        if self.override is not None and (forced := self.override(argv)) is not None:
            return forced
        if self.stub_pytest and "pytest" in argv:
            return RunResult(0, "stubbed")
        result = self.inner(argv, cwd, env)
        if self.after is not None:
            self.after(argv)
        return result


def _candidate(checkout: Path) -> tuple[dict[str, EvalReport], dict[str, int], dict[str, int]]:
    comparison = json.loads((checkout / COMPARISON_PATH).read_text())
    tags = weekly_models(comparison)
    reports = {
        tag: from_json((checkout / baseline_path(tag)).read_text(encoding="utf-8")) for tag in tags
    }
    peaks = {tag: 1_000_000_000 + i for i, tag in enumerate(tags)}
    manifest = load_manifest(checkout / MANIFEST_PATH)
    return reports, peaks, manifest


def _apply(
    checkout: Path,
    env: Mapping[str, str] | None,
    run: Runner,
    *,
    manifest: dict[str, int] | None = None,
) -> tuple[ApplyResult, dict[str, int], dict[str, int]]:
    reports, peaks, full_manifest = _candidate(checkout)
    used = full_manifest if manifest is None else manifest
    result = apply_candidate(
        checkout,
        version=CANDIDATE,
        reports=reports,
        peaks=peaks,
        manifest=used,
        run=run,
        python=(sys.executable,),
        env=env,
    )
    return result, peaks, used


def _porcelain(checkout: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain"], cwd=checkout, capture_output=True, text=True, check=True
    ).stdout


def test_changed_set_equals_allowlist(checkout: Path, child_env: dict[str, str]) -> None:
    result, _peaks, manifest = _apply(checkout, child_env, _Wrapped())
    reports, _, _ = _candidate(checkout)
    assert result.build_error is None, result.failure
    assert result.verified, result.failure
    assert set(result.changed) == set(ALLOWED_PATHS(manifest, reports))
    assert result.rebuilt_recommended is not None


def test_no_stale_pin_outside_exempt_paths(checkout: Path, child_env: dict[str, str]) -> None:
    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped())
    assert result.verified, result.failure
    assert find_pin_hits(checkout, PINNED_ENGINE) == {}
    comparison = json.loads((checkout / COMPARISON_PATH).read_text())
    assert comparison["pinned_engine"] == CANDIDATE


def test_stale_pin_left_behind_fails_verification(
    checkout: Path, child_env: dict[str, str]
) -> None:
    _, _, manifest = _candidate(checkout)
    short = {k: v for k, v in manifest.items() if k != "CLAUDE.md"}
    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped(), manifest=short)
    assert not result.verified
    assert result.failure is not None
    assert "stale pin" in result.failure
    assert "CLAUDE.md" in result.failure


def test_results_pass_the_five_focused_tests(checkout: Path, child_env: dict[str, str]) -> None:
    result, _peaks, _manifest = _apply(checkout, child_env, SubprocessRunner(timeout=300))
    assert result.failure is None, result.failure
    assert result.verified


def test_failing_focused_tests_fail_verification_with_the_output(
    checkout: Path, child_env: dict[str, str]
) -> None:
    def fail_tests(argv: Sequence[str]) -> RunResult | None:
        return RunResult(1, "FAILED test_drift.py::test_x") if "pytest" in argv else None

    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped(override=fail_tests))
    assert not result.verified
    assert result.failure is not None
    assert "focused eval tests failed" in result.failure
    assert "test_drift.py::test_x" in result.failure
    assert result.changed


def test_new_file_outside_allowlist_fails_verification(
    checkout: Path, child_env: dict[str, str]
) -> None:
    def stray(argv: Sequence[str]) -> None:
        if "orchestrator.eval.pagegen" in argv:
            (checkout / "README.md").write_text("stray\n")

    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped(after=stray))
    assert not result.verified
    assert result.failure is not None
    assert "README.md" in result.failure


def test_edit_to_tracked_file_outside_allowlist_fails_verification(
    checkout: Path, child_env: dict[str, str]
) -> None:
    def stray(argv: Sequence[str]) -> None:
        if "orchestrator.eval.pagegen" in argv:
            with (checkout / "server/orchestrator/pyproject.toml").open("a") as handle:
                handle.write("\n# stray\n")

    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped(after=stray))
    assert not result.verified
    assert result.failure is not None
    assert "server/orchestrator/pyproject.toml" in result.failure


@pytest.mark.parametrize(
    "marker",
    ["comparison_build", "eval_convert_reports", "orchestrator.eval.pagegen"],
)
def test_a_failing_build_step_is_reported_not_raised(
    checkout: Path, child_env: dict[str, str], marker: str
) -> None:
    def broken(argv: Sequence[str]) -> RunResult | None:
        return RunResult(1, "boom: step broke") if any(marker in a for a in argv) else None

    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped(override=broken))
    assert not result.verified
    assert result.build_error is not None
    assert "boom" in result.build_error
    assert result.failure == result.build_error
    assert "server/orchestrator/eval/autobump/memory.json" not in result.changed
    assert result.changed
    if marker == "comparison_build":
        assert result.rebuilt_recommended is None
    else:
        assert result.rebuilt_recommended is not None


def test_a_guide_without_the_published_state_markers_is_reported(
    checkout: Path, child_env: dict[str, str]
) -> None:
    guide = checkout / "server/orchestrator/src/orchestrator/eval/CLAUDE.md"
    text = guide.read_text(encoding="utf-8")
    guide.write_text(text.replace("<!-- autobump:published-state -->", ""), encoding="utf-8")
    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped())
    assert not result.verified
    assert result.build_error is not None
    assert "published state refresh failed" in result.build_error


def test_unreadable_comparison_is_reported_not_raised(
    checkout: Path, child_env: dict[str, str]
) -> None:
    comparison = checkout / COMPARISON_PATH
    reports, peaks, manifest = _candidate(checkout)

    def attempt() -> ApplyResult:
        return apply_candidate(
            checkout,
            version=CANDIDATE,
            reports=reports,
            peaks=peaks,
            manifest=manifest,
            run=_Wrapped(),
            python=(sys.executable,),
            env=child_env,
        )

    comparison.write_text("{not json", encoding="utf-8")
    result = attempt()
    assert not result.verified
    assert result.failure is not None
    assert result.build_error is None
    comparison.unlink()
    result = attempt()
    assert not result.verified
    assert result.failure is not None


def test_unwritable_baseline_directory_is_reported_not_raised(
    checkout: Path, child_env: dict[str, str]
) -> None:
    reports, peaks, manifest = _candidate(checkout)
    shutil.rmtree(checkout / BASELINES_DIR)
    result = apply_candidate(
        checkout,
        version=CANDIDATE,
        reports=reports,
        peaks=peaks,
        manifest=manifest,
        run=_Wrapped(),
        python=(sys.executable,),
        env=child_env,
    )
    assert not result.verified
    assert result.failure is not None
    assert result.build_error is None


def test_empty_memory_json_is_seeded_with_every_measured_peak(
    checkout: Path, child_env: dict[str, str]
) -> None:
    assert load_memory(checkout / MEMORY_PATH) == {}
    result, peaks, _manifest = _apply(checkout, child_env, _Wrapped())
    assert result.verified, result.failure
    memory = json.loads((checkout / MEMORY_PATH).read_text())
    assert memory["engine"] == CANDIDATE
    assert memory["models"] == peaks
    assert load_memory(checkout / MEMORY_PATH) == peaks


@pytest.mark.parametrize("seed", ["{}", '{"engine": "0.1.0"}'])
def test_memory_without_models_is_a_valid_seed(
    checkout: Path, child_env: dict[str, str], seed: str
) -> None:
    (checkout / MEMORY_PATH).write_text(seed, encoding="utf-8")
    _git(checkout, "commit", "-q", "-am", "seed")
    result, peaks, _manifest = _apply(checkout, child_env, _Wrapped())
    assert result.verified, result.failure
    assert load_memory(checkout / MEMORY_PATH) == peaks


@pytest.mark.parametrize(
    "bad",
    ["{not json", "[]", '{"models": []}', '{"models": {"a": -1}}', '{"models": {"a": true}}'],
)
def test_corrupt_memory_json_fails_loudly_and_leaves_the_tree_alone(
    checkout: Path, child_env: dict[str, str], bad: str
) -> None:
    (checkout / MEMORY_PATH).write_text(bad, encoding="utf-8")
    _git(checkout, "commit", "-q", "-am", "corrupt")
    result, _peaks, _manifest = _apply(checkout, child_env, _Wrapped())
    assert not result.verified
    assert result.failure is not None
    assert "memory.json" in result.failure
    assert (checkout / MEMORY_PATH).read_text(encoding="utf-8") == bad
    assert _porcelain(checkout) == ""


def test_existing_memory_entries_are_kept_and_updated(
    checkout: Path, child_env: dict[str, str]
) -> None:
    reports, _, _ = _candidate(checkout)
    first = sorted(reports)[0]
    (checkout / MEMORY_PATH).write_text(
        json.dumps({"engine": "0.1.0", "models": {first: 1, "other:tag": 7}}), encoding="utf-8"
    )
    _git(checkout, "commit", "-q", "-am", "memory")
    result, peaks, _manifest = _apply(checkout, child_env, _Wrapped())
    assert result.verified, result.failure
    assert load_memory(checkout / MEMORY_PATH) == {**peaks, "other:tag": 7}


def test_env_none_does_not_leak_the_process_environment(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOTTO_TEST_SECRET_TOKEN", "hunter2")
    monkeypatch.setenv("UV_OFFLINE", "1")
    seen: list[Mapping[str, str] | None] = []

    def spy(argv: Sequence[str], cwd: Path | None = None, env: Mapping[str, str] | None = None):
        seen.append(env)
        return RunResult(1, "stop")

    apply_candidate(
        checkout,
        version=CANDIDATE,
        reports=_candidate(checkout)[0],
        peaks={},
        manifest=_candidate(checkout)[2],
        run=spy,
        python=(sys.executable,),
    )
    assert seen
    for env in seen:
        assert env is not None
        assert "SOTTO_TEST_SECRET_TOKEN" not in env
        assert env.get("UV_OFFLINE") == "1"
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_changed_handles_renames_and_untracked_files(tmp_path: Path) -> None:
    porcelain = "R  new.txt\0old.txt\0 M edited.txt\0?? fresh.txt\0"

    def fake(argv: Sequence[str], cwd: Path | None = None, env: Mapping[str, str] | None = None):
        return RunResult(0, porcelain)

    assert _changed(tmp_path, fake, {}) == ["edited.txt", "fresh.txt", "new.txt"]


def test_changed_raises_when_git_status_fails(tmp_path: Path) -> None:
    def fake(argv: Sequence[str], cwd: Path | None = None, env: Mapping[str, str] | None = None):
        return RunResult(128, "fatal: not a git repository")

    with pytest.raises(RuntimeError, match="git status failed"):
        _changed(tmp_path, fake, {})


def test_subprocess_runner_reports_missing_program_and_bad_argv(tmp_path: Path) -> None:
    runner = SubprocessRunner(timeout=5)
    assert runner(["definitely-not-a-program"], tmp_path, {"PATH": ""}).returncode == 127
    assert runner([], tmp_path, {}).returncode == 127
    assert runner(["bad\0arg"], tmp_path, {"PATH": os.environ["PATH"]}).returncode == 127


def test_subprocess_runner_timeout_kills_a_grandchild_holding_the_pipe(tmp_path: Path) -> None:
    runner = SubprocessRunner(timeout=1.0, kill_grace=1.0)
    script = "echo started; (sleep 30; echo late) & wait"
    started = time.monotonic()
    result = runner(["/bin/sh", "-c", script], tmp_path, {"PATH": os.environ["PATH"]})
    elapsed = time.monotonic() - started
    assert result.timed_out
    assert result.returncode == 124
    assert "started" in result.output
    assert "late" not in result.output
    assert elapsed < 10


def test_subprocess_runner_normal_run_is_not_timed_out(tmp_path: Path) -> None:
    result = SubprocessRunner(timeout=10)(
        ["/bin/sh", "-c", "echo out; echo err >&2; exit 3"], tmp_path, {"PATH": os.environ["PATH"]}
    )
    assert (result.returncode, result.timed_out) == (3, False)
    assert "out" in result.output
    assert "err" in result.output


def test_subprocess_runner_does_not_inherit_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOTTO_TEST_SECRET_TOKEN", "hunter2")
    monkeypatch.setenv("HOME", str(tmp_path))
    runner = SubprocessRunner(timeout=10)
    probe = ["/bin/sh", "-c", "echo token=${SOTTO_TEST_SECRET_TOKEN-unset}"]
    explicit = runner(probe, tmp_path, {"PATH": os.environ["PATH"]})
    assert "token=unset" in explicit.output
    default = runner(probe, tmp_path)
    assert "token=unset" in default.output
    assert "SOTTO_TEST_SECRET_TOKEN" not in minimal_environment()
