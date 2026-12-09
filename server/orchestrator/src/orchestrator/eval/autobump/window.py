# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The measurement window (#53, spec sections 4 and 11).

`run_window` stops the live agents, serves the candidate engine as a transient job, runs each
model's suite and puts the live set back. Safety rules, in order of importance:

1. Nothing is stopped before the settings check passes and the run lock is held. A second start
   fails with `lock.LockHeld` and touches nothing.
2. The live set is restored in a `finally`, whatever the suite or the body raised. The restore is
   retried three times. If it still fails, `paused` is written (`restart_failed`), the attention
   issue is requested, and the lock stays (phase `restoring`) so `recover` repairs it later.
3. The lock is released only after the restore verified and the agents-stopped flag was cleared.
4. The deadline and the per-attempt limit are enforced by the window itself: each suite attempt
   runs on a worker thread and the window polls it on the injected clock every 2 seconds
   (sampling memory each time). A stuck attempt is abandoned, never waited for, and the caller's
   `abandon` hook is called at once (before the restore) so the binding can kill the suite
   runner: nothing here guarantees the stuck call ends, and the restore starts the live engine on
   the same port, so an unkilled call could reach it. The abandoned thread is a daemon, so it
   cannot hold the process open. After an abandoned attempt nothing else runs.
5. Completeness is explicit: a PR is opened only when `WindowResult.usable` is True.
   The lock's own deadline carries a grace period so `recover` cannot take it over while this
   process is still restoring.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import re
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.config import Config, check_suite_settings
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.guards import Attempt
from orchestrator.eval.autobump.recover import restore_live_set
from orchestrator.eval.autobump.services import MemorySampler, filter_live_env
from orchestrator.eval.autobump.state import State, StateCorruptError, set_paused
from orchestrator.eval.baseline import SUITE_VERSION
from orchestrator.eval.types import EvalReport

# Runs one model's suite and returns its report: `(model tag, host label) -> EvalReport`.
# The window cannot interrupt a blocking call, only abandon it. The production binding (Task 24)
# must therefore honour a timeout itself where it can (a hard kill of the runner after the suite
# timeout), and raise `SuiteFailed` on a crash, a timeout or an incomplete report.
SuiteRunner = Callable[[str, str], EvalReport]

ATTEMPTS_PER_MODEL = 2
RESTORE_TRIES = 3
RESTORE_RETRY_SECONDS = 5.0
SAMPLE_SECONDS = 2.0
START_GRACE_SECONDS = 2.0  # real time bound on the first wait; it ends when the attempt does
CANDIDATE_WAIT = timedelta(minutes=2)
CANDIDATE_POLL_SECONDS = 2.0
LOCK_GRACE = timedelta(minutes=30)
_lock = lock  # `run_window` has a parameter named `lock`, which hides the module


class SuiteFailed(Exception):
    """A suite attempt crashed, timed out or produced an incomplete report."""


class SettingsMismatch(Exception):
    """The suite settings differ from the reference baselines; nothing was stopped."""


@dataclass
class WindowResult:
    """What the window produced. This is the completeness contract for the caller.

    A PR may be opened only when `usable` is True. Any other result is reported, never turned
    into a PR, whatever the guards say about the reports.

    Arguments:
        reports: The complete, valid reports, in the order the models ran.
        attempts: One entry per model that was started, including models that failed twice.
        aborted: None only when every model has a complete valid report and the live set was
            restored. Otherwise a reason: `deadline`, `suite_timeout`, `candidate_version`,
            `candidate_lost`, `models_failed` (a model failed twice) or `restart_failed` (the
            live set could not be restored; the lock stays).
        completed_models: Tags with a complete valid report.
        missing_models: Every requested model with none, whatever the reason.
        finished_late: True when the deadline passed after the last model completed. Not an
            abort: the reports are complete, but spec section 10 allows no PR after the deadline.
    """

    reports: list[EvalReport] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    aborted: str | None = None
    completed_models: list[str] = field(default_factory=list)
    missing_models: list[str] = field(default_factory=list)
    finished_late: bool = False

    @property
    def usable(self) -> bool:
        """The single gate for opening a PR: complete, not aborted and not past the deadline."""
        return (
            self.aborted is None
            and not self.missing_models
            and not self.finished_late
            and bool(self.reports)
        )


def _hard_deadline(started: datetime, hhmm: str) -> datetime:
    """Return the next `HH:MM` at or after `started`, in the clock's own timezone.

    Arguments:
        started: The run start (timezone-aware).
        hhmm: The configured local deadline.

    Returns:
        The instant the whole window must end by.
    """
    hour, minute = (int(part) for part in hhmm.split(":"))
    deadline = started.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if deadline <= started:
        deadline += timedelta(days=1)
    return deadline


def _tree_pids(env: AutobumpEnv, binary: str) -> list[int]:
    """List the candidate server and runner pids.

    The pattern is anchored: only a process whose command line starts with the candidate's
    absolute binary path matches, never one that merely mentions it (this process included).

    Arguments:
        env: The run environment.
        binary: The candidate's absolute `ollama` path.

    Returns:
        The matching pids, without this process.
    """
    pattern = f"^{re.escape(binary)}( |$)"
    out = env.run(["pgrep", "-f", pattern]).output
    own = env.proc.own_pid()
    return [int(tok) for tok in out.split() if tok.isdigit() and int(tok) != own]


def _check_references(references: Sequence[EvalReport]) -> None:
    problems = [
        p for ref in references for p in check_suite_settings(ref, suite_version=SUITE_VERSION)
    ]
    if problems:
        raise SettingsMismatch("; ".join(sorted(set(problems))))


def _await_candidate(env: AutobumpEnv, version: str, now: Callable[[], datetime]) -> bool:
    """Wait for `/api/version` to report the candidate. Returns whether it did.

    `now` must read the same clock as `env.clock`, which does the sleeping.
    """
    limit = now() + CANDIDATE_WAIT
    while True:
        try:
            if env.ollama.version() == version:
                return True
        except Exception:  # the engine is still starting; the limit bounds the wait
            pass
        if now() >= limit:
            return False
        env.clock.sleep(CANDIDATE_POLL_SECONDS)


def _stop_live(env: AutobumpEnv) -> None:
    for label in (env.orchestrator_label, env.sidecar_label, env.ollama_label):
        env.launchctl.stop(label)


def _start_attempt(suite: SuiteRunner, model: str, host_label: str) -> Future[EvalReport]:
    """Run one suite attempt on a daemon thread, so an abandoned one cannot hold the process."""
    future: Future[EvalReport] = Future()

    def work() -> None:
        try:
            future.set_result(suite(model, host_label))
        except Exception as exc:  # handed to the poller, which decides what it means
            future.set_exception(exc)
        except BaseException:  # SystemExit and the like end only this attempt
            future.set_exception(SuiteFailed("the suite worker exited"))

    threading.Thread(target=work, daemon=True).start()
    return future


def _take(env: AutobumpEnv, sampler: MemorySampler, binary: str) -> None:
    with contextlib.suppress(Exception):  # a failed reading never fails the suite
        sampler.sample(_tree_pids(env, binary))


def _wait_for(
    *,
    env: AutobumpEnv,
    future: Future[EvalReport],
    sampler: MemorySampler,
    binary: str,
    now: Callable[[], datetime],
    began: datetime,
    limit: timedelta,
    deadline: datetime,
) -> str:
    """Poll an attempt on the injected clock, sampling memory every `SAMPLE_SECONDS`.

    Arguments:
        env: The run environment (its clock does the sleeping).
        future: The running attempt.
        sampler: The model's memory sampler.
        binary: The candidate binary, for the process tree.
        now: The current instant (the same clock as `env.clock`).
        began: When the attempt started.
        limit: The per-attempt limit.
        deadline: The hard deadline.

    Returns:
        `done`, `timeout` or `deadline`.
    """
    concurrent.futures.wait([future], timeout=START_GRACE_SECONDS)
    while True:
        _take(env, sampler, binary)
        if future.done():
            return "done"
        if now() - began >= limit:
            return "timeout"
        if now() >= deadline:
            return "deadline"
        env.clock.sleep(SAMPLE_SECONDS)


def _measure(
    *,
    env: AutobumpEnv,
    cfg: Config,
    model: str,
    host_label: str,
    binary: str,
    suite: SuiteRunner,
    now: Callable[[], datetime],
    deadline: datetime,
    result: WindowResult,
    abandon: Callable[[], None] | None,
) -> bool:
    """Run one model (one retry) and record it. Returns False when the window must end."""
    sampler = MemorySampler(env.run)
    limit = timedelta(minutes=cfg.suite_timeout_minutes)
    tries = 0
    report: EvalReport | None = None
    deadline_hit = False
    restarted = False
    stuck: str | None = None
    while tries < ATTEMPTS_PER_MODEL and report is None and stuck is None:
        if now() >= deadline:
            deadline_hit = True
            break
        tries += 1
        began = now()
        future = _start_attempt(suite, model, host_label)
        outcome = _wait_for(
            env=env,
            future=future,
            sampler=sampler,
            binary=binary,
            now=now,
            began=began,
            limit=limit,
            deadline=deadline,
        )
        if outcome == "done":
            try:
                candidate = future.result()
                if now() - began > limit:
                    raise SuiteFailed("attempt ran past the suite timeout")
                if check_suite_settings(candidate):
                    raise SuiteFailed("report settings differ from the baselines")
                report = candidate
            except SuiteFailed:
                pass  # a failed attempt; the loop retries once
        else:
            stuck = outcome  # abandoned: the hook must stop the call before the restore runs
            if abandon is not None:
                with contextlib.suppress(Exception):  # a broken hook never blocks the restore
                    abandon()
            deadline_hit = outcome == "deadline"
        restarted = restarted or not env.launchctl.is_loaded(env.candidate_label)
        if restarted:
            break
        if report is None and stuck is None and now() >= deadline:
            deadline_hit = True
    if tries or deadline_hit:
        result.attempts.append(
            Attempt(
                model=model,
                attempts=max(tries, 1),
                deadline_hit=deadline_hit,
                engine_restarted=restarted,
                report_complete=report is not None,
                peak_footprint_bytes=sampler.peak if sampler.source != "none" else None,
                swap_growth_bytes=sampler.swap_growth,
                memory_source=sampler.source,
            )
        )
    if report is not None:
        result.reports.append(report)
    if restarted:
        result.aborted = "candidate_lost"
        return False
    if stuck is not None:
        result.aborted = "deadline" if stuck == "deadline" else "suite_timeout"
        return False
    if deadline_hit:
        result.aborted = "deadline"
        return False
    return True


def _body(
    *,
    env: AutobumpEnv,
    cfg: Config,
    version: str,
    install_path: Path,
    models: list[str],
    suite: SuiteRunner,
    now: Callable[[], datetime],
    deadline: datetime,
    live_env: dict[str, str],
    result: WindowResult,
    abandon: Callable[[], None] | None,
) -> None:
    state = env.state.load()
    state.agents_stopped = True
    env.state.save(state)  # recover needs this flag if this process dies below
    _stop_live(env)
    binary = str(install_path / "bin" / "ollama")
    env.launchctl.submit_candidate(env.candidate_label, binary, filter_live_env(live_env))
    if not _await_candidate(env, version, now):
        result.aborted = "candidate_version"
        return
    host_label = f"reference:mini-ollama-{version}"
    for model in models:
        if now() >= deadline:
            result.aborted = "deadline"
            return
        if not _measure(
            env=env,
            cfg=cfg,
            model=model,
            host_label=host_label,
            binary=binary,
            suite=suite,
            now=now,
            deadline=deadline,
            result=result,
            abandon=abandon,
        ):
            return
    result.finished_late = now() >= deadline


def _restore_live(env: AutobumpEnv) -> bool:
    """Restore and verify the live set, up to three tries. Pause and notify on failure.

    Returns:
        True when verified and the agents-stopped flag is cleared.
    """
    for attempt in range(RESTORE_TRIES):
        try:
            restore_live_set(env)
            break
        except Exception:  # RestoreError or a launchctl failure: try again, then give up
            if attempt + 1 < RESTORE_TRIES:
                env.clock.sleep(RESTORE_RETRY_SECONDS)
    else:
        set_paused(env.state_dir, "restart_failed")
        with contextlib.suppress(Exception):
            env.notify("restart_failed")
        return False
    try:
        state = env.state.load()
    except StateCorruptError:
        state = State()
    state.agents_stopped = False
    env.state.save(state)
    return True


def run_window(
    *,
    env: AutobumpEnv,
    cfg: Config,
    version: str,
    install_path: Path,
    models: list[str],
    suite: SuiteRunner,
    now: Callable[[], datetime],
    live_env: dict[str, str] | None = None,
    references: Sequence[EvalReport] = (),
    abandon: Callable[[], None] | None = None,
    lock: lock.LockHandle | None = None,
) -> WindowResult:
    """Measure the models on the candidate engine, then restore the live set.

    Arguments:
        env: The run environment.
        cfg: The autobump settings (deadline, per-attempt timeout).
        version: The candidate engine version (`/api/version` must report it).
        install_path: The candidate's install directory (holds `bin/ollama`).
        models: The model tags to measure. The recommended one runs first; the rest keep order.
        suite: Runs one model's suite and returns its report (see `SuiteRunner`). It raises
            `SuiteFailed` on a crash, timeout or incomplete report. The window enforces the
            per-attempt limit and the deadline by abandoning the call, so the binding should
            also honour a timeout itself where it can.
        now: The current timezone-aware instant. It must read the same clock as `env.clock`,
            which does all the sleeping (polling, restore retries).
        live_env: The live Ollama plist environment for the candidate job. It is filtered to
            the allowlist again here (`services.filter_live_env`), so a secret never reaches the
            candidate job even if the caller passes a raw environment.
        references: Reference baseline reports; their settings must match the suite's, checked
            before anything is stopped.
        abandon: Called once, before the restore, when an attempt is abandoned (timeout or
            deadline). The production binding supplies a hook that kills or cancels the suite
            runner, since the restore brings the live engine up on the same port. An exception
            in the hook is ignored.
        lock: An already held run lock to adopt instead of acquiring one (the weekly pipeline
            holds it from discovery on, so no gap exists around the window). Its phase moves to
            `window`, then `restoring`. The window never releases an adopted lock, even after a
            verified restore: the caller does. A lock that cannot be adopted (lost or replaced)
            raises `LockHeld` before anything is stopped.

    Returns:
        The reports, the per-model attempts and why the run aborted, if it did.

    Raises:
        SettingsMismatch: A reference baseline's settings differ from the repository's.
        lock.LockHeld: Another run (or recovery) holds the lock.
    """
    _check_references(references)
    started = now()
    deadline = _hard_deadline(started, cfg.window_deadline_local)
    adopted = lock is not None
    if lock is not None:
        handle = lock
        try:
            handle.set_phase("window")
        except (_lock.LockLost, _lock.LockError) as exc:
            raise _lock.LockHeld("the adopted run lock is no longer held") from exc
    else:
        handle = _lock.acquire(
            env.lock_path, phase="window", deadline=deadline + LOCK_GRACE, proc=env.proc
        )
    recommended = env.recommended_model()
    ordered = sorted(models, key=lambda m: m != recommended)  # stable: recommended first
    result = WindowResult()
    restored = False
    try:
        _body(
            env=env,
            cfg=cfg,
            version=version,
            install_path=install_path,
            models=ordered,
            suite=suite,
            now=now,
            deadline=deadline,
            live_env=dict(live_env or {}),
            result=result,
            abandon=abandon,
        )
    finally:
        with contextlib.suppress(_lock.LockError, _lock.LockLost):
            handle.set_phase("restoring")
        restored = _restore_live(env)
        if restored and not adopted:
            handle.release()
    result.completed_models = [r.model_tag for r in result.reports]
    result.missing_models = [m for m in ordered if m not in result.completed_models]
    if result.missing_models and result.aborted is None:
        result.aborted = "models_failed"
    if not restored:
        result.aborted = "restart_failed"
    return result
