# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The weekly autobump pipeline (#53, spec sections 2 to 10 and 12).

`run_weekly` wires the committed modules together. Order, exactly:

1. Stand-down checks with no network and no agent touched: `enabled` off, the `paused` file, a
   live `switch.lock`. Then `recover`, then the run lock (phase `discovering`).
2. The token check (the first GitHub call fails closed on a 401, a missing expiry or an expired
   token), before any agent stops.
3. Discovery against the pin on `origin/main`, then a clean worktree cut from `origin/main`, then
   the install (phase `installing`). A failed download leaves every agent alone.
4. The window. `run_window` takes the run lock itself, so this module releases its own handle
   just before and takes it again (phase `finishing`) after. The gap touches no agent.
5. Only when `WindowResult.usable` is True: apply the candidate in the worktree (to learn the
   rebuilt recommendation), evaluate the guards, verify offline, commit, push, open the PR and,
   when `auto_merge` is on, poll for the merge.

Branching rule: a model missing after two suite failures, a deadline, a restart failure or a
failed offline verification opens no PR and posts an issue comment. Any other guard trip opens a
review PR. `shadow_completed` goes up once for a run that reached guard evaluation and opened a
PR while `auto_merge` is false. A shadow run never requests a merge.

If GitHub is unreachable once the result exists, the result is kept in `unpushed_result` for
`tend` to retry. Nothing here logs or stores the token.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.anchor import AnchorError, load_anchor, load_memory
from orchestrator.eval.autobump.apply import (
    MEMORY_PATH,
    ApplyResult,
    apply_candidate,
    baseline_path,
)
from orchestrator.eval.autobump.config import (
    DRAWS_PER_TASK,
    Config,
    check_suite_settings,
    weekly_models,
)
from orchestrator.eval.autobump.counts import report_counts
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.github import REPO_PREFIX, AuthError, GitHub, GitHubError
from orchestrator.eval.autobump.guards import Attempt, CandidateRun, GuardResult, evaluate_guards
from orchestrator.eval.autobump.install import Fetcher, InstallResult, install_engine
from orchestrator.eval.autobump.merge import MergeOutcome, content_hash, poll_until
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH, PinSiteError, load_manifest
from orchestrator.eval.autobump.pr import branch_name, open_pr, supersede
from orchestrator.eval.autobump.pr_text import (
    MemoryRow,
    ModelRow,
    render_commit_message,
    render_issue_comment,
    render_pr_body,
)
from orchestrator.eval.autobump.recover import recover
from orchestrator.eval.autobump.release import Candidate, select_candidate
from orchestrator.eval.autobump.runner import minimal_environment
from orchestrator.eval.autobump.state import InstalledInfo, State, StateCorruptError, paused
from orchestrator.eval.autobump.switcher import SWITCH_LOCK, read_pin_from_origin
from orchestrator.eval.autobump.tend import FilesFn, default_allowlisted_files
from orchestrator.eval.autobump.token import (
    FailClosed,
    TokenShapeError,
    fail_closed,
    fail_on_401,
    require_unexpired,
)
from orchestrator.eval.autobump.window import (
    RESTORE_TRIES,
    SettingsMismatch,
    SuiteFailed,
    SuiteRunner,
    WindowResult,
    run_window,
)
from orchestrator.eval.baseline import SUITE_VERSION, from_json
from orchestrator.eval.types import EvalReport
from orchestrator.model.tags import sanitize_tag

log = logging.getLogger(__name__)

ANCHOR_PATH = "server/orchestrator/eval/autobump/anchor.json"
MANIFEST_PATH = "server/orchestrator/eval/autobump/pin_sites.json"
TEMPLATE_PATH = ".github/pull_request_template.md"
ATTENTION_TITLE = "Engine autobump needs attention"
ATTENTION_LABEL = "autobump"
RESOLVE_REASON = "weekly_clean"
SIGNATURE_REASON = "engine_signature_changed"
LOCK_SPAN = timedelta(hours=14)  # the window (to 07:00) plus the merge poll, with room
ABANDON_BOUND_SECONDS = 10.0
COMMIT_NAME = "autobump"
COMMIT_EMAIL = "autobump@users.noreply.github.com"
SUITE_SEED = 7
STUB_NAME = "dry-run"

Status = Literal[
    "disabled",
    "paused",
    "switch_lock",
    "held",
    "restore_failed",
    "state_corrupt",
    "token_failure",
    "github_error",
    "fetch_failed",
    "no_candidate",
    "download_failed",
    "worktree_failed",
    "settings_mismatch",
    "no_pr",
    "pr_opened",
    "pr_skipped",
    "unpushed",
    "dry_run",
]


@dataclass
class WeeklyResult:
    """What one weekly run did.

    Arguments:
        status: How the run ended. `pr_opened` and `unpushed` mean a PR was (or will be, through
            `tend`) opened; `no_pr` means a result was produced but no PR may be opened (see
            `reason`); `dry_run` is a dry run that evaluated the guards. Anything else is a
            stand-down or an abort before a result.
        version: The candidate version, when one was chosen.
        reason: A fixed code for `no_pr` (`download_failed`, `engine_start_failed`,
            `suite_failed`, `deadline`, `restart_failed`, `verification_failed`).
        guards: The guard outcome, when the guards ran.
        pr_number: The pull request number, when one was opened.
        pr_url: The pull request page, when one was opened.
        merged: True when the merge poll merged the pull request.
        shadow_counted: True when this run raised `shadow_completed`.
        install_notes: Lines about the engine signature (a changed state or team id).
    """

    status: Status
    version: str | None = None
    reason: str | None = None
    guards: GuardResult | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    merged: bool = False
    shadow_counted: bool = False
    install_notes: list[str] = field(default_factory=list)


ApplyFn = Callable[..., ApplyResult]


@dataclass(frozen=True)
class WeeklyDeps:
    """Everything `run_weekly` needs besides the environment, GitHub and the config.

    Arguments:
        repo_dir: The dedicated clone (fetched each run; worktrees are cut from `origin/main`).
        local_dir: The directory holding the per-version engine directories.
        fetch_releases: Returns the decoded Ollama releases listing (one page of 50).
        fetch: Downloads the engine archive.
        free_bytes: Reports free disk bytes for a path.
        suite: Runs one model's suite (see `window.SuiteRunner`).
        ram_bytes: Returns the host's physical RAM in bytes.
        live_env: The live Ollama plist environment for the candidate job.
        abandon: Cancels or kills the suite runner. Wrapped in `bounded` here, so a hook that
            hangs cannot hold up the restore.
        apply: Applies and verifies the candidate (defaults to `apply.apply_candidate`).
        python: The command prefix that starts the orchestrator's interpreter.
        recorded_reports: Candidate reports for a dry run; defaults to the reference baselines
            relabeled with the candidate version.
        allowlisted_files: Returns a pull request's allowlisted files at a head SHA, for the
            merge poll; defaults to the contents-API reader of `tend`.
    """

    repo_dir: Path
    local_dir: Path
    fetch_releases: Callable[[], list[Any]]
    fetch: Fetcher
    free_bytes: Callable[[Path], int]
    suite: SuiteRunner
    ram_bytes: Callable[[], int]
    live_env: Mapping[str, str] = field(default_factory=dict)
    abandon: Callable[[], None] | None = None
    apply: ApplyFn = apply_candidate
    python: Sequence[str] = ("uv", "run", "python")
    recorded_reports: Mapping[str, EvalReport] | None = None
    allowlisted_files: FilesFn | None = None


# ---------------------------------------------------------------------------
# Production helpers Task 25 wires
# ---------------------------------------------------------------------------


def bounded(
    hook: Callable[[], None] | None, *, seconds: float = ABANDON_BOUND_SECONDS
) -> Callable[[], None] | None:
    """Wrap a hook so it can never hold the caller for more than `seconds`.

    The window calls its `abandon` hook synchronously before the restore, so a hook that hangs
    would hold the restore up. The wrapped hook runs on a daemon thread and the caller waits for
    it only up to `seconds`. An exception in the hook is swallowed.

    Arguments:
        hook: The hook, or None.
        seconds: The longest the caller waits.

    Returns:
        The bounded hook, or None when there was none.
    """
    if hook is None:
        return None

    def run() -> None:
        with contextlib.suppress(Exception):
            hook()

    def call() -> None:
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(seconds)

    return call


class ProcessSuiteRunner:
    """The production `SuiteRunner`: one `sotto-eval` child process per attempt.

    A child process (not a thread) so `cancel` can really stop a stuck suite before the restore
    brings the live engine up on the same port. It passes the fixed settings of the reference
    baselines (8 draws, seed 7, thinking off, no judge, `--emit-baseline`) and reads the written
    baseline back.

    Arguments:
        command: The argv prefix that runs the eval CLI (for example the interpreter and a
            `-c` program that calls `orchestrator.eval.cli.main`).
        ollama_host: The base URL of the candidate engine.
        timeout_seconds: Hard limit for one attempt; the child is killed past it.
        scratch: A directory for the baseline output of each attempt.
        env: The child environment; defaults to the minimal environment.
    """

    def __init__(
        self,
        *,
        command: Sequence[str],
        ollama_host: str,
        timeout_seconds: float,
        scratch: Path,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._command = list(command)
        self._host = ollama_host
        self._timeout = timeout_seconds
        self._scratch = scratch
        self._env = dict(minimal_environment() if env is None else env)
        self._proc: subprocess.Popen[bytes] | None = None
        self._guard = threading.Lock()

    def __call__(self, model: str, host_label: str) -> EvalReport:
        """Run one model's suite.

        Arguments:
            model: The model tag.
            host_label: The host label to record on the report.

        Returns:
            The complete report.

        Raises:
            SuiteFailed: The child failed to start, crashed, timed out, was cancelled, or wrote
                no valid report with the reference settings.
        """
        self._scratch.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(dir=self._scratch, prefix="suite-"))
        argv = [
            *self._command,
            "--model",
            model,
            "--host-label",
            host_label,
            "--ollama-host",
            self._host,
            "--samples",
            str(DRAWS_PER_TASK),
            "--seed",
            str(SUITE_SEED),
            "--emit-baseline",
            "--baseline-dir",
            str(out),
        ]
        try:
            try:
                proc = subprocess.Popen(
                    argv,
                    env=self._env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except (OSError, ValueError) as exc:
                raise SuiteFailed("the suite process could not start") from exc
            with self._guard:
                self._proc = proc
            try:
                code = proc.wait(timeout=self._timeout)
            except subprocess.TimeoutExpired:
                self._stop(proc)
                raise SuiteFailed("the suite timed out") from None
            if code != 0:
                raise SuiteFailed("the suite process failed")
            try:
                path = out / SUITE_VERSION / f"{sanitize_tag(model)}.json"
                report = from_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError) as exc:
                raise SuiteFailed("the suite wrote no readable report") from exc
            if check_suite_settings(report):
                raise SuiteFailed("the report settings differ from the baselines")
            return report
        finally:
            with self._guard:
                self._proc = None
            shutil.rmtree(out, ignore_errors=True)

    def cancel(self) -> None:
        """Stop the running child and its group (the window's `abandon` hook; bounded)."""
        with self._guard:
            proc = self._proc
        if proc is not None:
            self._stop(proc)

    @staticmethod
    def _stop(proc: subprocess.Popen[bytes], grace: float = 3.0) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, sig)
            try:
                proc.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                continue


def eval_command() -> list[str]:
    """The argv prefix that runs the `sotto-eval` entry point with this interpreter."""
    return [
        sys.executable,
        "-c",
        "import sys; from orchestrator.eval.cli import main; sys.exit(main())",
    ]


def stub_archive(version: str) -> bytes:
    """Build an engine archive whose `ollama` prints the version (for a dry run).

    Arguments:
        version: The version the stub reports.

    Returns:
        A gzip tar holding a top-level executable script named `ollama`.
    """
    script = f'#!/bin/sh\necho "ollama version is {version}"\n'.encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        info = tarfile.TarInfo("ollama")
        info.size = len(script)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(script))
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _switch_lock_live(env: AutobumpEnv) -> bool:
    """Whether a `switch.lock` exists that is not provably stale (unreadable counts as live)."""
    try:
        info = lock.read(env.lock_path.parent / SWITCH_LOCK)
        return info is not None and not lock.is_stale(info, now=env.clock.now(), proc=env.proc)
    except lock.LockError:
        return True


def _say(gh: GitHub, event: str, **kwargs: Any) -> None:
    """Post one comment on the attention issue (opening it when absent). Best effort.

    A failed post never changes the run's outcome; a rejected token still surfaces.
    """
    text = render_issue_comment(event, **kwargs)
    try:
        listing = (
            gh.get(f"{REPO_PREFIX}issues?state=open&labels={ATTENTION_LABEL}&per_page=100").body
            or []
        )
        found = next(
            (i for i in listing if "pull_request" not in i and i.get("title") == ATTENTION_TITLE),
            None,
        )
        if found is None:
            gh.post(
                f"{REPO_PREFIX}issues",
                {"title": ATTENTION_TITLE, "body": text, "labels": [ATTENTION_LABEL]},
            )
        else:
            gh.post(f"{REPO_PREFIX}issues/{found['number']}/comments", {"body": text})
    except AuthError:
        raise
    except GitHubError:
        log.warning("weekly: the attention issue could not be updated")


def _check_name(failure: str | None) -> str:
    """Map an apply failure to a fixed check name (never free text)."""
    text = failure or ""
    for prefix, name in (
        ("changed outside the allowlist", "allowlist"),
        ("stale pin", "stale_pin"),
        ("focused eval tests", "focused_tests"),
        ("pin rewrite", "pin_rewrite"),
        ("comparison build", "comparison_build"),
        ("verdict restamp", "verdict_restamp"),
        ("page generation", "page_generation"),
        ("published state", "published_state"),
    ):
        if text.startswith(prefix):
            return name
    return "apply"


def _rate(passes: int, draws: int) -> float:
    return passes / draws if draws else 0.0


def _git_env() -> dict[str, str]:
    env = minimal_environment()
    env.update(
        {
            "GIT_AUTHOR_NAME": COMMIT_NAME,
            "GIT_AUTHOR_EMAIL": COMMIT_EMAIL,
            "GIT_COMMITTER_NAME": COMMIT_NAME,
            "GIT_COMMITTER_EMAIL": COMMIT_EMAIL,
        }
    )
    return env


def _stub_cand(cand: Candidate, archive: bytes) -> Candidate:
    return dataclasses.replace(cand, sha256=hashlib.sha256(archive).hexdigest())


def _window_event(wr: WindowResult) -> tuple[str, str | None]:
    """Map an unusable window to an issue event and the model it concerns."""
    if wr.aborted == "restart_failed":
        return "restart_failed", None
    if wr.aborted in ("candidate_version", "candidate_lost"):
        return "engine_start_failed", None
    if wr.aborted == "deadline" or (wr.aborted is None and wr.finished_late):
        return "deadline", None
    failed = next((a.model for a in wr.attempts if not a.report_complete), None)
    model = failed or (wr.missing_models[0] if wr.missing_models else None)
    return "suite_failed", model


@dataclass
class _Tree:
    """The facts read from the clean worktree."""

    root: Path
    comparison: dict[str, Any]
    models: list[str]
    references: dict[str, EvalReport]


# ---------------------------------------------------------------------------
# The pipeline
# ---------------------------------------------------------------------------


def run_weekly(
    *,
    env: AutobumpEnv,
    gh: GitHub,
    cfg: Config,
    deps: WeeklyDeps,
    dry_run: bool = False,
    force_version: str | None = None,
) -> WeeklyResult:
    """Run the weekly pipeline once.

    Arguments:
        env: The run environment.
        gh: The GitHub client (it holds the token; nothing here reads or logs it).
        cfg: The autobump config.
        deps: The injected edges (clone, downloads, suite runner, host facts).
        dry_run: Install into a scratch directory with a stub engine and evaluate the guards
            against recorded reports. No agent is touched, no lock or state is written and
            nothing is pushed or posted.
        force_version: Run this version even when it was attempted before (only the attempted
            check is bypassed).

    Returns:
        The result. A stand-down or a fail-closed stop is a status, not an exception.
    """
    if not cfg.enabled:
        log.info("weekly: autobump is disabled in the config; standing down")
        return WeeklyResult("disabled")
    if paused(env.state_dir):
        log.info("weekly: the paused file exists; standing down")
        return WeeklyResult("paused")
    if _switch_lock_live(env):
        log.info("weekly: a switch is in progress; standing down")
        return WeeklyResult("switch_lock")
    handle: lock.LockHandle | None = None
    if not dry_run:
        outcome = recover(env=env)
        if outcome == "held":
            return WeeklyResult("held")
        if outcome == "failed":
            return WeeklyResult("restore_failed")
        try:
            handle = lock.acquire(
                env.lock_path,
                phase="discovering",
                deadline=env.clock.now() + LOCK_SPAN,
                proc=env.proc,
            )
        except (lock.LockHeld, lock.LockError):
            return WeeklyResult("held")
    pipeline = _Pipeline(env, gh, cfg, deps, dry_run, force_version, handle)
    try:
        return pipeline.run()
    except AuthError:
        reason = 401
    except TokenShapeError:
        reason = 0
    except FailClosed:
        return WeeklyResult("token_failure")
    except GitHubError:
        log.warning("weekly: GitHub could not be reached")
        return WeeklyResult("github_error", pipeline.version)
    finally:
        pipeline.close()
    try:
        if reason:
            fail_on_401(env, reason)
        fail_closed(env, "token_failure")
    except FailClosed:
        return WeeklyResult("token_failure", pipeline.version)


class _Pipeline:
    """One run's mutable bookkeeping (lock handle, worktree, chosen version)."""

    def __init__(
        self,
        env: AutobumpEnv,
        gh: GitHub,
        cfg: Config,
        deps: WeeklyDeps,
        dry_run: bool,
        force_version: str | None,
        handle: lock.LockHandle | None,
    ) -> None:
        self.env = env
        self.gh = gh
        self.cfg = cfg
        self.deps = deps
        self.dry_run = dry_run
        self.force = force_version
        self.handle = handle
        self.version: str | None = None
        self._worktree: Path | None = None
        self._scratch: Path | None = None

    # -- cleanup -----------------------------------------------------------

    def close(self) -> None:
        """Release the lock and remove the worktree and any scratch install."""
        if self.handle is not None:
            self.handle.release()
            self.handle = None
        if self._worktree is not None:
            with contextlib.suppress(Exception):
                self.env.run(
                    ["git", "worktree", "remove", "--force", str(self._worktree)],
                    cwd=self.deps.repo_dir,
                )
            shutil.rmtree(self._worktree, ignore_errors=True)
            self._worktree = None
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None

    def _phase(self, phase: str) -> bool:
        """Move the run lock to a phase. False when the lock was lost."""
        if self.handle is None:
            return True
        try:
            self.handle.set_phase(phase)
        except (lock.LockLost, lock.LockError):
            self.handle = None
            return False
        return True

    # -- steps -------------------------------------------------------------

    def _token_check(self) -> None:
        """Make the first GitHub call; fail closed on a 401 or a bad or expired token."""
        try:
            self.gh.get(f"{REPO_PREFIX}pulls?state=open&per_page=1")
        except AuthError:
            fail_on_401(self.env, 401)
        except TokenShapeError:
            fail_closed(self.env, "token_failure")
        expiry = self.gh.expiry
        if expiry is None:
            fail_closed(self.env, "token_failure")
        require_unexpired(self.env, expiry, self.env.clock.now().date())

    def _discover(self, state: State) -> tuple[Candidate | None, str, str] | WeeklyResult:
        """Fetch `origin/main`, read the pin and pick a candidate."""
        env, repo = self.env, self.deps.repo_dir
        if env.run(["git", "fetch", "--quiet", "origin", "main"], cwd=repo).returncode != 0:
            return WeeklyResult("fetch_failed")
        try:
            pin = read_pin_from_origin(env.run, repo)
        except ValueError:
            return WeeklyResult("fetch_failed")
        sha = env.run(["git", "rev-parse", "origin/main"], cwd=repo).output.strip()
        if not sha:
            return WeeklyResult("fetch_failed")
        try:
            releases = list(self.deps.fetch_releases())
        except Exception:
            log.warning("weekly: the release listing could not be read")
            return WeeklyResult("github_error")
        attempted = frozenset(state.attempted)
        if self.force is not None:
            releases = [
                r for r in releases if isinstance(r, dict) and r.get("tag_name") == f"v{self.force}"
            ]
            attempted = frozenset()
        cand = select_candidate(
            releases,
            pin=pin,
            now=env.clock.now(),
            min_age_days=self.cfg.min_release_age_days,
            attempted=attempted,
        )
        return cand, pin, sha

    def _make_tree(self, version: str) -> _Tree | None:
        """Cut a clean worktree from `origin/main` and read the references from it."""
        env, repo = self.env, self.deps.repo_dir
        root = env.state_dir / "worktrees" / f"ollama-{version}"
        self._worktree = root
        if root.exists():
            env.run(["git", "worktree", "remove", "--force", str(root)], cwd=repo)
            shutil.rmtree(root, ignore_errors=True)
        root.parent.mkdir(parents=True, exist_ok=True)
        env.run(["git", "worktree", "prune"], cwd=repo)
        made = env.run(
            ["git", "worktree", "add", "-B", branch_name(version), str(root), "origin/main"],
            cwd=repo,
        )
        if made.returncode != 0:
            return None
        try:
            comparison = _load_json(root / COMPARISON_PATH)
            models = weekly_models(comparison)
            references: dict[str, EvalReport] = {}
            for tag in models:
                path = root / baseline_path(tag)
                if path.is_file():
                    references[tag] = from_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return _Tree(root, comparison, models, references)

    def _install(self, cand: Candidate, local_dir: Path, fetch: Fetcher) -> InstallResult:
        return install_engine(
            cand,
            local_dir=local_dir,
            fetch=fetch,
            run=self.env.run,
            free_bytes=self.deps.free_bytes,
        )

    def _mark(self, state: State, outcome: str) -> None:
        assert self.version is not None
        state.attempted[self.version] = outcome
        self.env.state.save(state)

    def run(self) -> WeeklyResult:
        """Run the steps after the stand-down checks and the lock."""
        env, cfg = self.env, self.cfg
        try:
            state = env.state.load()
        except StateCorruptError:
            log.error("weekly: the state file is corrupt; standing down")
            return WeeklyResult("state_corrupt")
        if not self.dry_run:
            self._token_check()
        found = self._discover(state)
        if isinstance(found, WeeklyResult):
            return found
        cand, pin, base_sha = found
        if cand is None:
            log.info("weekly: no candidate release")
            if not self.dry_run:
                env.resolve(RESOLVE_REASON)
            return WeeklyResult("no_candidate")
        version = self.version = cand.version
        if not self._phase("installing"):
            return WeeklyResult("held", version)
        if self.dry_run:
            return self._dry_run(cand)

        try:
            installed = self._install(cand, self.deps.local_dir, self.deps.fetch)
        except Exception:
            self._mark(state, "download_failed")
            _say(self.gh, "download_failed", version=version)
            return WeeklyResult("no_pr", version, "download_failed")
        state.installed[version] = InstalledInfo(checksum_ok=True)
        env.state.save(state)
        notes = list(installed.notes)
        if notes:
            with contextlib.suppress(Exception):
                env.notify(SIGNATURE_REASON)

        tree = self._make_tree(version)
        if tree is None:
            return WeeklyResult("worktree_failed", version, install_notes=notes)

        # run_window takes the run lock itself, so hand ours back for the window.
        if self.handle is not None:
            self.handle.release()
            self.handle = None
        try:
            wr = run_window(
                env=env,
                cfg=cfg,
                version=version,
                install_path=installed.path,
                models=tree.models,
                suite=self.deps.suite,
                now=env.clock.now,
                live_env=dict(self.deps.live_env),
                references=list(tree.references.values()),
                abandon=bounded(self.deps.abandon),
            )
        except lock.LockHeld:
            return WeeklyResult("held", version, install_notes=notes)
        except SettingsMismatch:
            return WeeklyResult("settings_mismatch", version, install_notes=notes)
        with contextlib.suppress(lock.LockHeld, lock.LockError):
            self.handle = lock.acquire(
                env.lock_path,
                phase="finishing",
                deadline=env.clock.now() + LOCK_SPAN,
                proc=env.proc,
            )

        state = env.state.load()  # the window rewrote the agents-stopped flag
        if not wr.usable:
            event, model = _window_event(wr)
            self._mark(state, event)
            kwargs: dict[str, Any] = {"version": version}
            if model:
                kwargs["model"] = model
            if event == "restart_failed":
                kwargs.update(attempts=RESTORE_TRIES, urgent=True)
            _say(self.gh, event, **kwargs)
            return WeeklyResult("no_pr", version, event, install_notes=notes)
        result = self._finish(state, wr, tree, base_sha, pin)
        result.install_notes = notes
        return result

    # -- guards, verification, publication ---------------------------------

    def _evaluate(self, wr: WindowResult, tree: _Tree, applied: ApplyResult) -> GuardResult | None:
        """Run the guards on the measured reports. None when the anchor cannot be read."""
        assert self.version is not None
        try:
            anchor = load_anchor(tree.root / ANCHOR_PATH)
            memory = load_memory(tree.root / MEMORY_PATH)
        except (AnchorError, OSError):
            return None
        candidate = CandidateRun(
            version=self.version,
            reports={r.model_tag: r for r in wr.reports},
            attempts=wr.attempts,
            rebuilt_recommended=applied.rebuilt_recommended,
            build_error=applied.build_error,
            ram_bytes=self.deps.ram_bytes(),
        )
        return evaluate_guards(
            candidate,
            tree.references,
            anchor,
            memory,
            str(tree.comparison["recommended"]),
            self.cfg,
        )

    def _rows(self, wr: WindowResult, tree: _Tree) -> tuple[list[ModelRow], list[MemoryRow]]:
        try:
            memory = load_memory(tree.root / MEMORY_PATH)
        except (AnchorError, OSError):
            memory = {}
        rows: list[ModelRow] = []
        peaks: list[MemoryRow] = []
        for report in wr.reports:
            total, _ = report_counts(report)
            ref = tree.references.get(report.model_tag)
            previous = None
            if ref is not None:
                ref_total, _ = report_counts(ref)
                previous = _rate(ref_total.passes, ref_total.draws)
            verdict = "none"
            with contextlib.suppress(OSError, ValueError, KeyError):
                stamped = from_json(
                    (tree.root / baseline_path(report.model_tag)).read_text(encoding="utf-8")
                )
                verdict = stamped.verdict.code if stamped.verdict else "none"
            rows.append(
                ModelRow(report.model_tag, _rate(total.passes, total.draws), previous, verdict)
            )
        for attempt in wr.attempts:
            if attempt.peak_footprint_bytes is not None:
                peaks.append(
                    MemoryRow(
                        attempt.model, attempt.peak_footprint_bytes, memory.get(attempt.model)
                    )
                )
        return rows, peaks

    def _finish(
        self, state: State, wr: WindowResult, tree: _Tree, base_sha: str, pin: str
    ) -> WeeklyResult:
        env = self.env
        version = self.version
        assert version is not None
        peaks = {a.model: a.peak_footprint_bytes for a in wr.attempts if a.peak_footprint_bytes}
        try:
            manifest = load_manifest(tree.root / MANIFEST_PATH)
        except (OSError, ValueError, PinSiteError):
            return self._no_verification(state, "manifest")
        applied = self.deps.apply(
            tree.root,
            version=version,
            reports={r.model_tag: r for r in wr.reports},
            peaks=peaks,
            manifest=manifest,
            run=env.run,
            python=self.deps.python,
        )
        guards = self._evaluate(wr, tree, applied)
        if guards is None:
            return self._no_verification(state, "anchor")
        state.installed.setdefault(version, InstalledInfo(checksum_ok=True)).evaluated = True
        if not applied.verified:
            return self._no_verification(state, _check_name(applied.failure))
        rows, memory_rows = self._rows(wr, tree)
        git = _git_env()
        committed = (
            env.run(["git", "add", "--", *applied.changed], cwd=tree.root, env=git).returncode == 0
            and env.run(
                ["git", "commit", "--no-verify", "-F", "-"],
                cwd=tree.root,
                env=git,
                input=render_commit_message(version, rows),
            ).returncode
            == 0
        )
        if not committed:
            return self._no_verification(state, "commit")
        try:
            template = (tree.root / TEMPLATE_PATH).read_text(encoding="utf-8")
            body = render_pr_body(version, rows, guards, memory_rows, template)
            hashed = content_hash(
                {
                    p: (tree.root / p).read_bytes()
                    for p in applied.changed
                    if (tree.root / p).is_file()
                }
            )
        except (OSError, ValueError):
            return self._no_verification(state, "body")
        return self._publish(state, version, body, guards, hashed, base_sha)

    def _no_verification(self, state: State, check: str) -> WeeklyResult:
        """Record a failed offline verification: no push, an issue comment."""
        version = self.version
        assert version is not None
        self._mark(state, "verification_failed")
        _say(self.gh, "verification_failed", version=version, check=check)
        return WeeklyResult("no_pr", version, "verification_failed")

    def _store_unpushed(
        self, state: State, version: str, body: str, guards: GuardResult, hashed: str, sha: str
    ) -> None:
        state.unpushed_result = {
            "version": version,
            "body": body,
            "guards": dataclasses.asdict(guards),
            "content_hash": hashed,
            "base_sha": sha,
        }
        state.attempted[version] = "unpushed"
        self.env.state.save(state)

    def _publish(
        self,
        state: State,
        version: str,
        body: str,
        guards: GuardResult,
        hashed: str,
        base_sha: str,
    ) -> WeeklyResult:
        env, gh, cfg = self.env, self.gh, self.cfg
        pr = None
        try:
            if not gh.push_branch(branch_name(version)).ok:
                raise GitHubError("the push failed")
            with contextlib.suppress(GitHubError):  # a failed supersede never blocks the PR
                supersede(gh, state, version)
            pr = open_pr(
                gh,
                version=version,
                body=body,
                guards=guards,
                content_hash=hashed,
                state=state,
                base_sha=base_sha,
            )
        except AuthError:
            self._store_unpushed(state, version, body, guards, hashed, base_sha)
            raise
        except (GitHubError, ValueError):
            self._store_unpushed(state, version, body, guards, hashed, base_sha)
            with contextlib.suppress(GitHubError):
                _say(gh, "push_pending", version=version)
            return WeeklyResult("unpushed", version, guards=guards)
        result = WeeklyResult("pr_skipped" if pr.skipped else "pr_opened", version, guards=guards)
        if pr.skipped or pr.number is None:
            env.state.save(state)
            return result
        result.pr_number, result.pr_url = pr.number, pr.url
        state.installed[version].pr = pr.number
        state.unpushed_result = None
        if not cfg.auto_merge:
            state.shadow_completed += 1
            result.shadow_counted = True
        env.state.save(state)
        if cfg.auto_merge and pr.pending_merge:
            files_fn = self.deps.allowlisted_files or default_allowlisted_files(gh)
            number = pr.number
            outcome = poll_until(
                gh,
                pr=number,
                cfg=cfg,
                state=state,
                paused=lambda: paused(env.state_dir),
                allowlisted_files=lambda sha: files_fn(number, sha),
                clock=env.clock,
            )
            if outcome is MergeOutcome.merged:
                state.pending_merge.pop(number, None)
                env.state.save(state)
                result.merged = True
        env.resolve(RESOLVE_REASON)
        return result

    # -- dry run ------------------------------------------------------------

    def _dry_run(self, cand: Candidate) -> WeeklyResult:
        """Install a stub engine into a scratch directory and judge recorded reports."""
        env = self.env
        version = cand.version
        scratch = self._scratch = env.state_dir / STUB_NAME
        shutil.rmtree(scratch, ignore_errors=True)
        archive = stub_archive(version)

        def fetch(url: str, dest: Path) -> None:
            dest.write_bytes(archive)

        try:
            self._install(_stub_cand(cand, archive), scratch, fetch)
        except Exception:
            return WeeklyResult("download_failed", version)
        tree = self._make_tree(version)
        if tree is None:
            return WeeklyResult("worktree_failed", version)
        label = f"reference:mini-ollama-{version}"
        recorded = self.deps.recorded_reports
        reports = {
            tag: dataclasses.replace(report, host_label=label)
            for tag, report in (recorded or tree.references).items()
        }
        try:
            anchor = load_anchor(tree.root / ANCHOR_PATH)
            memory = load_memory(tree.root / MEMORY_PATH)
        except (AnchorError, OSError):
            return WeeklyResult("dry_run", version, "anchor_unreadable")
        attempts = [
            Attempt(tag, 1, False, False, True, memory.get(tag), 0, "footprint") for tag in reports
        ]
        candidate = CandidateRun(
            version=version,
            reports=reports,
            attempts=attempts,
            rebuilt_recommended=str(tree.comparison["recommended"]),
            build_error=None,
            ram_bytes=self.deps.ram_bytes(),
        )
        guards = evaluate_guards(
            candidate,
            tree.references,
            anchor,
            memory,
            str(tree.comparison["recommended"]),
            self.cfg,
        )
        return WeeklyResult("dry_run", version, guards=guards)


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data
