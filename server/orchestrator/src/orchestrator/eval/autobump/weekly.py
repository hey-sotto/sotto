# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The weekly autobump pipeline (#53, spec sections 2 to 10 and 12).

`run_weekly` wires the committed modules together. Order, exactly:

1. Stand-down checks with no network and no agent touched: `enabled` off, the `paused` file, a
   live `switch.lock`. Then `recover`, then the run lock (phase `discovering`).
2. The token check (the first GitHub call fails closed on a 401, a missing expiry or an expired
   token), before any agent stops. The expiry is recorded in the state file.
3. Discovery against the pin on `origin/main`, the install (phase `installing`) and a clean
   worktree cut from the recorded `origin/main` commit. A failed download leaves every agent
   alone. The version is marked `in_progress` before the window starts, so a run that dies in
   the window is never retried blindly (`--force` overrides).
4. The window adopts this run's lock (`run_window(lock=...)`), so the lock is held from the
   first step to the last and never re-acquired. After a failed restore the window's lock stays
   for `recover`, and this module leaves it alone.
5. Only when `WindowResult.usable` is True: apply the candidate in the worktree (to learn the
   rebuilt recommendation), evaluate the guards, verify offline, commit, push, open the PR and,
   when `auto_merge` is on, poll for the merge.

Branching rule: a model missing after two suite failures, a deadline, a restart failure or a
failed offline verification (allowlist, stale pin, focused tests, commit) opens no PR and posts
an issue comment. A failed comparison build is not a verification failure: it trips guard 4
(`build_error`) and opens a review PR, as spec section 5 says. Any other guard trip opens a
review PR too. `shadow_completed` goes up once for a run that reached guard evaluation and
opened a PR while `auto_merge` is false. A shadow run never requests a merge.

Failures that stop a run before a result are never silent: `settings_mismatch` and
`state_corrupt` write `paused` (a person must act), `worktree_failed` and a lost lock mark the
version attempted, and each calls `env.notify` once with a fixed reason code.

If GitHub is unreachable once the result exists (a transport error), the result is kept in
`unpushed_result` for `tend` to retry. A push that git or the remote refuses (non-fast-forward,
a branch that already exists, a wrong remote or git version) is different: it is never forced
and a retry would fail the same way, so the version is marked `push_rejected`, the attention
issue gets a typed comment and nothing is stored. If the pull request is created but a later
step fails, its number is saved right away and a retry resumes it. Nothing here logs or stores
the token.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.anchor import AnchorError, load_anchor, load_memory
from orchestrator.eval.autobump.apply import (
    ALLOWED_PATHS,
    MEMORY_PATH,
    ApplyResult,
    apply_candidate,
    baseline_path,
)
from orchestrator.eval.autobump.attention import post_attention
from orchestrator.eval.autobump.config import Config, weekly_models
from orchestrator.eval.autobump.counts import report_counts
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.github import (
    REPO_PREFIX,
    AuthError,
    GitHub,
    GitHubError,
    GitVersionError,
    RemoteError,
)
from orchestrator.eval.autobump.guards import Attempt, CandidateRun, GuardResult, evaluate_guards
from orchestrator.eval.autobump.install import (
    Fetcher,
    InstallResult,
    PreviousSignature,
    install_engine,
)
from orchestrator.eval.autobump.merge import MergeOutcome, content_hash, poll_until
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH, PinSiteError, load_manifest
from orchestrator.eval.autobump.pr import (
    OUTCOME_PASSED,
    OUTCOME_TRIPPED,
    branch_name,
    open_pr,
    supersede,
)
from orchestrator.eval.autobump.pr_text import (
    MemoryRow,
    ModelRow,
    render_commit_message,
    render_pr_body,
)
from orchestrator.eval.autobump.recover import recover
from orchestrator.eval.autobump.release import Candidate, parse_version, select_candidate
from orchestrator.eval.autobump.runner import minimal_environment
from orchestrator.eval.autobump.state import (
    InstalledInfo,
    PauseReason,
    State,
    StateCorruptError,
    paused,
    set_paused,
)
from orchestrator.eval.autobump.suite_runner import (  # noqa: F401  (public names, re-exported)
    DEFAULT_BOUND_SECONDS,
    ProcessSuiteRunner,
    bounded,
    eval_command,
    stub_archive,
)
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
    SuiteRunner,
    WindowResult,
    run_window,
)
from orchestrator.eval.baseline import from_json
from orchestrator.eval.types import EvalReport

log = logging.getLogger(__name__)

ANCHOR_PATH = "server/orchestrator/eval/autobump/anchor.json"
MANIFEST_PATH = "server/orchestrator/eval/autobump/pin_sites.json"
TEMPLATE_PATH = ".github/pull_request_template.md"
RESOLVE_REASON = "weekly_clean"
SIGNATURE_REASON = "engine_signature_changed"
LOCK_LOST_REASON = "lock_lost"
WORKTREE_REASON = "worktree_failed"
LOCK_SPAN = timedelta(hours=14)  # the window (to 07:00) plus the merge poll, with room
ABANDON_BOUND_SECONDS = DEFAULT_BOUND_SECONDS
COMMIT_NAME = "autobump"
COMMIT_EMAIL = "autobump@users.noreply.github.com"
STUB_NAME = "dry-run"
IN_PROGRESS = "in_progress"
REJECTED_MARKERS = (
    "[rejected]",
    "[remote rejected]",
    "non-fast-forward",
    "fetch first",
    "already exists",
)
_PR_OUTCOMES = frozenset({OUTCOME_PASSED, OUTCOME_TRIPPED})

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
# Small helpers
# ---------------------------------------------------------------------------


def _switch_lock_live(env: AutobumpEnv) -> bool:
    """Report whether a `switch.lock` exists that is not provably stale.

    Arguments:
        env: The run environment (its lock directory holds `switch.lock`).

    Returns:
        True for a live lock; an unreadable one counts as live.
    """
    try:
        info = lock.read(env.lock_path.parent / SWITCH_LOCK)
        return info is not None and not lock.is_stale(info, now=env.clock.now(), proc=env.proc)
    except lock.LockError:
        return True


def _check_name(failure: str | None) -> str:
    """Map an apply failure message to a fixed check name (never free text).

    Arguments:
        failure: `ApplyResult.failure`.

    Returns:
        A short fixed token for the issue comment.
    """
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
    """Return passes over draws, or 0 for no draws."""
    return passes / draws if draws else 0.0


def _git_env() -> dict[str, str]:
    """Return the child environment for a commit: minimal, with a fixed neutral identity."""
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
    """Return the candidate re-pointed at a stub archive (its sha256 replaced)."""
    return dataclasses.replace(cand, sha256=hashlib.sha256(archive).hexdigest())


def _window_event(wr: WindowResult) -> tuple[str, str | None]:
    """Map an unusable window to an issue event and the model it concerns.

    Arguments:
        wr: The window result.

    Returns:
        The `pr_text` event name and the model tag, when the event has one.
    """
    if wr.aborted == "restart_failed":
        return "restart_failed", None
    if wr.aborted in ("candidate_version", "candidate_lost"):
        return "engine_start_failed", None
    if wr.aborted == "deadline" or (wr.aborted is None and wr.finished_late):
        return "deadline", None
    failed = next((a.model for a in wr.attempts if not a.report_complete), None)
    model = failed or (wr.missing_models[0] if wr.missing_models else None)
    return "suite_failed", model


def _previous_signature(state: State, version: str) -> PreviousSignature | None:
    """Return the signature recorded for the newest other install, if any.

    Arguments:
        state: The autobump state (`installed[v].extra` carries `signature_state`, `team_id`).
        version: The candidate version (excluded).

    Returns:
        The newest recorded signature, or None when no install recorded one.
    """
    best: tuple[tuple[int, int, int], PreviousSignature] | None = None
    for other, info in state.installed.items():
        key = parse_version(f"v{other}")
        recorded = info.extra.get("signature_state")
        if (
            other == version
            or key is None
            or recorded not in ("unsigned", "ad-hoc", "developer-id", "unknown")
        ):
            continue
        team = info.extra.get("team_id")
        found = (key, PreviousSignature(recorded, team if isinstance(team, str) else None))
        if best is None or key > best[0]:
            best = found
    return best[1] if best else None


def _load_json(path: Path) -> dict[str, Any]:
    """Read a JSON object from a file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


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
            check is bypassed; a version that already has a pull request is left alone).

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
    finally:
        pipeline.close()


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

    # -- cleanup and small steps --------------------------------------------

    def close(self) -> None:
        """Release the lock (when still ours) and remove the worktree and any scratch install.

        A dry run also deletes the local branch its worktree created, so it leaves no ref in
        the clone. A real run keeps the branch for the unpushed retry.
        """
        if self.handle is not None:
            self.handle.release()
            self.handle = None
        if self._worktree is not None:
            run, repo = self.env.run, self.deps.repo_dir
            with contextlib.suppress(Exception):
                run(["git", "worktree", "remove", "--force", str(self._worktree)], cwd=repo)
            shutil.rmtree(self._worktree, ignore_errors=True)
            if self.dry_run and self.version is not None:
                with contextlib.suppress(Exception):
                    run(["git", "branch", "-D", branch_name(self.version)], cwd=repo)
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

    def _notify(self, reason: str) -> None:
        """Request the attention issue with a fixed code; a failing request never stops the run."""
        with contextlib.suppress(Exception):
            self.env.notify(reason)

    def _stand_down(self, reason: PauseReason, status: Status) -> WeeklyResult:
        """Write `paused`, notify once and stop: a person must act before the next run."""
        set_paused(self.env.state_dir, reason)
        self._notify(reason)
        return WeeklyResult(status, self.version)

    def _mark(self, state: State, outcome: str) -> None:
        """Record the version's outcome in the attempted map and save."""
        assert self.version is not None
        state.attempted[self.version] = outcome
        self.env.state.save(state)

    def _lost_lock(self, state: State | None) -> WeeklyResult:
        """Stop after the run lock was lost: mark the version, notify, touch nothing more."""
        if state is None:
            with contextlib.suppress(StateCorruptError):
                state = self.env.state.load()
        if state is not None and self.version is not None:
            self._mark(state, LOCK_LOST_REASON)
        self._notify(LOCK_LOST_REASON)
        return WeeklyResult("held", self.version)

    def _token_check(self, state: State) -> None:
        """Make the first GitHub call, fail closed on a bad token and record the expiry.

        Arguments:
            state: The autobump state; its `token_expiry` is updated and saved.

        Raises:
            FailClosed: The token is rejected, has no readable expiry or has expired.
        """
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
        state.token_expiry = expiry
        self.env.state.save(state)

    def _discover(self, state: State) -> tuple[Candidate | None, str] | WeeklyResult:
        """Fetch `origin/main`, read the pin and the fork point, and pick a candidate.

        Arguments:
            state: The autobump state (its attempted map is skipped).

        Returns:
            The candidate (or None) and the `origin/main` commit, or a stop result.
        """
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
        return cand, sha

    def _make_tree(self, version: str, base_sha: str) -> _Tree | None:
        """Cut a clean worktree from the recorded `origin/main` commit and read it.

        Arguments:
            version: The candidate version (names the branch and the directory).
            base_sha: The `origin/main` commit read at discovery.

        Returns:
            The worktree facts, or None when the worktree or its data cannot be made.
        """
        env, repo = self.env, self.deps.repo_dir
        root = env.state_dir / "worktrees" / f"ollama-{version}"
        self._worktree = root
        if root.exists():
            env.run(["git", "worktree", "remove", "--force", str(root)], cwd=repo)
            shutil.rmtree(root, ignore_errors=True)
        root.parent.mkdir(parents=True, exist_ok=True)
        env.run(["git", "worktree", "prune"], cwd=repo)
        made = env.run(
            ["git", "worktree", "add", "-B", branch_name(version), str(root), base_sha],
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

    def _install(
        self,
        cand: Candidate,
        local_dir: Path,
        fetch: Fetcher,
        previous: PreviousSignature | None = None,
    ) -> InstallResult:
        """Install the candidate engine through the injected download and disk seams."""
        return install_engine(
            cand,
            local_dir=local_dir,
            fetch=fetch,
            run=self.env.run,
            free_bytes=self.deps.free_bytes,
            previous=previous,
        )

    # -- the run -------------------------------------------------------------

    def run(self) -> WeeklyResult:
        """Run the pipeline, turning a token or GitHub failure into a status."""
        try:
            return self._steps()
        except AuthError:
            return self._fail_closed(401)
        except TokenShapeError:
            return self._fail_closed(0)
        except FailClosed:
            return WeeklyResult("token_failure", self.version)
        except GitHubError:
            log.warning("weekly: GitHub could not be reached")
            return WeeklyResult("github_error", self.version)

    def _fail_closed(self, status: int) -> WeeklyResult:
        """Pause on a rejected or unreadable token (a 401 mid-run included)."""
        try:
            if status:
                fail_on_401(self.env, status)
            fail_closed(self.env, "token_failure")
        except FailClosed:
            return WeeklyResult("token_failure", self.version)

    def _steps(self) -> WeeklyResult:
        """Discovery, install, window and finish."""
        env, cfg = self.env, self.cfg
        try:
            state = env.state.load()
        except StateCorruptError:
            log.error("weekly: the state file is corrupt; pausing")
            return self._stand_down("state_corrupt", "state_corrupt")
        if not self.dry_run:
            self._token_check(state)
        found = self._discover(state)
        if isinstance(found, WeeklyResult):
            return found
        cand, base_sha = found
        if cand is None:
            log.info("weekly: no candidate release")
            if not self.dry_run:
                env.resolve(RESOLVE_REASON)
            return WeeklyResult("no_candidate")
        version = self.version = cand.version
        if state.attempted.get(version) in _PR_OUTCOMES:
            log.info("weekly: %s already has a pull request; nothing to do", version)
            return WeeklyResult("pr_skipped", version)
        if not self._phase("installing"):
            return self._lost_lock(state)
        if self.dry_run:
            return self._dry_run(cand, base_sha)

        try:
            installed = self._install(
                cand, self.deps.local_dir, self.deps.fetch, _previous_signature(state, version)
            )
        except Exception:
            self._mark(state, "download_failed")
            post_attention(self.gh, "download_failed", version=version)
            return WeeklyResult("no_pr", version, "download_failed")
        info = state.installed.setdefault(version, InstalledInfo())
        info.checksum_ok = True
        info.extra["signature_state"] = installed.signature_state
        info.extra["team_id"] = installed.team_id
        env.state.save(state)
        notes = list(installed.notes)
        if notes:
            self._notify(SIGNATURE_REASON)

        tree = self._make_tree(version, base_sha)
        if tree is None:
            self._mark(state, WORKTREE_REASON)
            self._notify(WORKTREE_REASON)
            return WeeklyResult("worktree_failed", version, install_notes=notes)

        self._mark(state, IN_PROGRESS)  # a run that dies in the window is not retried blindly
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
                abandon=bounded(self.deps.abandon, seconds=ABANDON_BOUND_SECONDS),
                lock=self.handle,
            )
        except lock.LockHeld:
            self.handle = None
            result = self._lost_lock(None)
            result.install_notes = notes
            return result
        except SettingsMismatch:
            self._mark(env.state.load(), "settings_mismatch")
            result = self._stand_down("settings_mismatch", "settings_mismatch")
            result.install_notes = notes
            return result
        except Exception:
            # Agents may be down and the restore unverified: leave the lock file for `recover`.
            self.handle = None
            raise
        if wr.aborted == "restart_failed":
            self.handle = None  # the window keeps the lock for `recover`; never release it here
        elif not self._phase("finishing"):
            result = self._lost_lock(None)
            result.install_notes = notes
            return result

        state = env.state.load()  # the window rewrote the agents-stopped flag
        if not wr.usable:
            event, model = _window_event(wr)
            self._mark(state, event)
            kwargs: dict[str, Any] = {"version": version}
            if model:
                kwargs["model"] = model
            if event == "restart_failed":
                kwargs.update(attempts=RESTORE_TRIES, urgent=True)
            post_attention(self.gh, event, **kwargs)
            return WeeklyResult("no_pr", version, event, install_notes=notes)
        result = self._finish(state, wr, tree, base_sha)
        result.install_notes = notes
        return result

    # -- guards, verification, publication ---------------------------------

    def _evaluate(self, wr: WindowResult, tree: _Tree, applied: ApplyResult) -> GuardResult | None:
        """Run the four guards on the measured reports.

        Arguments:
            wr: The usable window result.
            tree: The worktree facts (references, anchor and memory files).
            applied: The apply result (its rebuilt recommendation or build error).

        Returns:
            The guard outcome, or None when the anchor or memory file cannot be read.
        """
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
        """Build the typed result and memory rows for the commit message and PR body.

        Arguments:
            wr: The usable window result.
            tree: The worktree facts (reference baselines, restamped verdicts, memory file).

        Returns:
            The model rows and the memory rows.
        """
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

    def _finish(self, state: State, wr: WindowResult, tree: _Tree, base_sha: str) -> WeeklyResult:
        """Apply, judge, verify, commit and publish a usable window's result.

        Arguments:
            state: The autobump state, loaded after the window.
            wr: The usable window result.
            tree: The worktree facts.
            base_sha: The `origin/main` commit the worktree was cut from.

        Returns:
            The run result (a PR, an unpushed result, or a no-PR verification failure).
        """
        env = self.env
        version = self.version
        assert version is not None
        reports = {r.model_tag: r for r in wr.reports}
        peaks = {a.model: a.peak_footprint_bytes for a in wr.attempts if a.peak_footprint_bytes}
        try:
            manifest = load_manifest(tree.root / MANIFEST_PATH)
        except (OSError, ValueError, PinSiteError):
            return self._no_verification(state, "manifest")
        applied = self.deps.apply(
            tree.root,
            version=version,
            reports=reports,
            peaks=peaks,
            manifest=manifest,
            run=env.run,
            python=self.deps.python,
        )
        guards = self._evaluate(wr, tree, applied)
        if guards is None:
            return self._no_verification(state, "anchor")
        state.installed.setdefault(version, InstalledInfo(checksum_ok=True)).evaluated = True
        # A failed comparison build is guard 4's `build_error` trip (a review PR), not a failed
        # verification. Everything else that is unverified opens no PR.
        build_failed = not applied.verified and applied.build_error is not None
        if not applied.verified and not build_failed:
            return self._no_verification(state, _check_name(applied.failure))
        if build_failed and set(applied.changed) - ALLOWED_PATHS(manifest, reports):
            return self._no_verification(state, "allowlist")
        rows, memory_rows = self._rows(wr, tree)
        git = _git_env()
        no_hooks = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        committed = (
            env.run(["git", "add", "--", *applied.changed], cwd=tree.root, env=git).returncode == 0
            and env.run(
                ["git", *no_hooks, "commit", "--no-verify", "-F", "-"],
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
        """Record a failed offline verification: no push and an issue comment.

        Arguments:
            state: The autobump state.
            check: The fixed name of the check that failed.

        Returns:
            The `no_pr` result.
        """
        version = self.version
        assert version is not None
        self._mark(state, "verification_failed")
        post_attention(self.gh, "verification_failed", version=version, check=check)
        return WeeklyResult("no_pr", version, "verification_failed")

    def _store_unpushed(
        self, state: State, version: str, body: str, guards: GuardResult, hashed: str, sha: str
    ) -> None:
        """Keep the finished result for `tend` to push and open later."""
        state.unpushed_result = {
            "version": version,
            "body": body,
            "guards": dataclasses.asdict(guards),
            "content_hash": hashed,
            "base_sha": sha,
        }
        state.attempted[version] = "unpushed"
        self.env.state.save(state)

    def _push_rejected(self, state: State, version: str) -> WeeklyResult:
        """Record a push the remote or git refused (never forced): mark, comment, no retry.

        Arguments:
            state: The autobump state.
            version: The candidate version.

        Returns:
            The `no_pr` result with reason `push_rejected`.
        """
        self._mark(state, "push_rejected")
        post_attention(self.gh, "push_rejected", version=version)
        return WeeklyResult("no_pr", version, "push_rejected")

    def _publish(
        self,
        state: State,
        version: str,
        body: str,
        guards: GuardResult,
        hashed: str,
        base_sha: str,
    ) -> WeeklyResult:
        """Push the branch, open the PR and (when `auto_merge`) poll for the merge.

        Arguments:
            state: The autobump state.
            version: The candidate version.
            body: The PR body.
            guards: The guard outcome.
            hashed: The content hash of the judged files.
            base_sha: The `origin/main` commit the branch was cut from.

        Returns:
            `pr_opened`, `pr_skipped`, or `unpushed` when GitHub could not be reached.

        Raises:
            AuthError: GitHub rejected the token (the result is stored first).
        """
        env, gh, cfg = self.env, self.gh, self.cfg
        try:
            try:
                pushed = gh.push_branch(branch_name(version))
            except (RemoteError, GitVersionError):
                return self._push_rejected(state, version)  # a local setup refusal, not the net
            if not pushed.ok:
                if any(m in pushed.output.lower() for m in REJECTED_MARKERS):
                    return self._push_rejected(state, version)
                raise GitHubError("the push could not reach the remote")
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
                on_created=lambda _n: env.state.save(state),  # keep the PR number if it fails
            )
        except AuthError:
            self._store_unpushed(state, version, body, guards, hashed, base_sha)
            raise
        except GitHubError:
            self._store_unpushed(state, version, body, guards, hashed, base_sha)
            post_attention(gh, "push_pending", version=version)
            return WeeklyResult("unpushed", version, guards=guards)
        result = WeeklyResult("pr_skipped" if pr.skipped else "pr_opened", version, guards=guards)
        if pr.skipped or pr.number is None:
            env.state.save(state)
            return result
        number = pr.number
        result.pr_number, result.pr_url = number, pr.url
        state.installed.setdefault(version, InstalledInfo(checksum_ok=True)).pr = number
        state.unpushed_result = None
        if not cfg.auto_merge:
            state.shadow_completed += 1
            result.shadow_counted = True
        env.state.save(state)
        if cfg.auto_merge and pr.pending_merge:
            files_fn = self.deps.allowlisted_files or default_allowlisted_files(gh)
            try:
                outcome = poll_until(
                    gh,
                    pr=number,
                    cfg=cfg,
                    state=state,
                    paused=lambda: paused(env.state_dir),
                    allowlisted_files=lambda sha: files_fn(number, sha),
                    clock=env.clock,
                )
            except AuthError:
                raise
            except GitHubError:
                log.warning("weekly: the merge poll could not read GitHub; tend will retry")
                outcome = MergeOutcome.not_ready
            if outcome is MergeOutcome.merged:
                state.pending_merge.pop(number, None)
                env.state.save(state)
                result.merged = True
        env.resolve(RESOLVE_REASON)
        return result

    # -- dry run ------------------------------------------------------------

    def _dry_run(self, cand: Candidate, base_sha: str) -> WeeklyResult:
        """Install a stub engine into a scratch directory and judge recorded reports.

        Arguments:
            cand: The chosen release (re-pointed at a generated stub archive).
            base_sha: The `origin/main` commit to read the references from.

        Returns:
            A `dry_run` result with the guard outcome (reason `anchor_unreadable` when the
            anchor or memory file cannot be read).
        """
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
        tree = self._make_tree(version, base_sha)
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
