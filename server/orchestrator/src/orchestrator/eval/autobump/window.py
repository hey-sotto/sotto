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
4. The deadline is checked before every attempt and after every attempt. The lock's own deadline
   carries a grace period so `recover` cannot take it over while this process is still restoring.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.config import Config, check_suite_settings
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.guards import Attempt
from orchestrator.eval.autobump.recover import _restore
from orchestrator.eval.autobump.services import MemorySampler
from orchestrator.eval.autobump.state import State, StateCorruptError, set_paused
from orchestrator.eval.baseline import SUITE_VERSION
from orchestrator.eval.types import EvalReport

SuiteRunner = Callable[[str, str], EvalReport]

ATTEMPTS_PER_MODEL = 2
RESTORE_TRIES = 3
RESTORE_RETRY_SECONDS = 5.0
SAMPLE_SECONDS = 2.0
CANDIDATE_WAIT = timedelta(minutes=2)
CANDIDATE_POLL_SECONDS = 2.0
LOCK_GRACE = timedelta(minutes=30)


class SuiteFailed(Exception):
    """A suite attempt crashed, timed out or produced an incomplete report."""


class SettingsMismatch(Exception):
    """The suite settings differ from the reference baselines; nothing was stopped."""


@dataclass
class WindowResult:
    """What the window produced.

    Arguments:
        reports: The complete reports, in the order the models ran.
        attempts: One entry per model that was started, including models that failed twice.
        aborted: None for a run to the end; else `deadline`, `candidate_version`,
            `candidate_lost` or `restart_failed` (the live set could not be restored).
    """

    reports: list[EvalReport] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    aborted: str | None = None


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
    """List the candidate server and runner pids (every process started from its binary)."""
    out = env.run(["pgrep", "-f", binary]).output
    return [int(tok) for tok in out.split() if tok.isdigit()]


class _Sampling:
    """Sample memory on a thread while one attempt runs. One reading at each end as well."""

    def __init__(self, env: AutobumpEnv, sampler: MemorySampler, binary: str) -> None:
        self._env = env
        self._sampler = sampler
        self._binary = binary
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _take(self) -> None:
        with contextlib.suppress(Exception):  # a failed reading never fails the suite
            self._sampler.sample(_tree_pids(self._env, self._binary))

    def _loop(self) -> None:
        self._take()
        while not self._stop.wait(SAMPLE_SECONDS):
            self._take()

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self._take()


def _check_references(references: Sequence[EvalReport]) -> None:
    problems = [
        p for ref in references for p in check_suite_settings(ref, suite_version=SUITE_VERSION)
    ]
    if problems:
        raise SettingsMismatch("; ".join(sorted(set(problems))))


def _await_candidate(env: AutobumpEnv, version: str, now: Callable[[], datetime]) -> bool:
    """Wait for `/api/version` to report the candidate. Returns whether it did."""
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


def _measure(
    *,
    env: AutobumpEnv,
    cfg: Config,
    model: str,
    host_label: str,
    binary: str,
    version: str,
    suite: SuiteRunner,
    now: Callable[[], datetime],
    deadline: datetime,
    result: WindowResult,
) -> bool:
    """Run one model (one retry) and record it. Returns False when the window must end."""
    sampler = MemorySampler(env.run)
    limit = timedelta(minutes=cfg.suite_timeout_minutes)
    tries = 0
    report: EvalReport | None = None
    deadline_hit = False
    restarted = False
    while tries < ATTEMPTS_PER_MODEL and report is None:
        if now() >= deadline:
            deadline_hit = True
            break
        tries += 1
        began = now()
        try:
            with _Sampling(env, sampler, binary):
                candidate = suite(model, host_label)
            if now() - began > limit:
                raise SuiteFailed("attempt ran past the suite timeout")
            if check_suite_settings(candidate):
                raise SuiteFailed("report settings differ from the baselines")
            report = candidate
        except SuiteFailed:
            pass
        restarted = restarted or not env.launchctl.is_loaded(env.candidate_label)
        if restarted:
            break
        if report is None and now() >= deadline:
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
    if deadline_hit or now() >= deadline:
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
) -> None:
    state = env.state.load()
    state.agents_stopped = True
    env.state.save(state)  # recover needs this flag if this process dies below
    _stop_live(env)
    binary = str(install_path / "bin" / "ollama")
    env.launchctl.submit_candidate(env.candidate_label, binary, live_env)
    if not _await_candidate(env, version, now):
        result.aborted = "candidate_version"
        return
    host_label = f"reference:mini-ollama-{version}"
    recommended = env.recommended_model()
    ordered = sorted(models, key=lambda m: m != recommended)  # stable: recommended first
    for model in ordered:
        if now() >= deadline:
            result.aborted = "deadline"
            return
        if not _measure(
            env=env,
            cfg=cfg,
            model=model,
            host_label=host_label,
            binary=binary,
            version=version,
            suite=suite,
            now=now,
            deadline=deadline,
            result=result,
        ):
            return


def _restore_live(env: AutobumpEnv) -> bool:
    """Restore and verify the live set, up to three tries. Pause and notify on failure.

    Returns:
        True when verified and the agents-stopped flag is cleared.
    """
    for attempt in range(RESTORE_TRIES):
        try:
            _restore(env)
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
) -> WindowResult:
    """Measure the models on the candidate engine, then restore the live set.

    Arguments:
        env: The run environment.
        cfg: The autobump settings (deadline, per-attempt timeout).
        version: The candidate engine version (`/api/version` must report it).
        install_path: The candidate's install directory (holds `bin/ollama`).
        models: The model tags to measure; the recommended one runs first.
        suite: Runs one model's suite and returns its report. Raises `SuiteFailed` on a crash,
            timeout or incomplete report.
        now: The current timezone-aware instant.
        live_env: The live Ollama plist environment for the candidate job.
        references: Reference baseline reports; their settings must match the suite's, checked
            before anything is stopped.

    Returns:
        The reports, the per-model attempts and why the run aborted, if it did.

    Raises:
        SettingsMismatch: A reference baseline's settings differ from the repository's.
        lock.LockHeld: Another run (or recovery) holds the lock.
    """
    _check_references(references)
    started = now()
    deadline = _hard_deadline(started, cfg.window_deadline_local)
    handle = lock.acquire(
        env.lock_path, phase="window", deadline=deadline + LOCK_GRACE, proc=env.proc
    )
    result = WindowResult()
    restored = False
    try:
        _body(
            env=env,
            cfg=cfg,
            version=version,
            install_path=install_path,
            models=models,
            suite=suite,
            now=now,
            deadline=deadline,
            live_env=dict(live_env or {}),
            result=result,
        )
    finally:
        with contextlib.suppress(lock.LockError, lock.LockLost):
            handle.set_phase("restoring")
        restored = _restore_live(env)
        if restored:
            handle.release()
    if not restored:
        result.aborted = "restart_failed"
    return result
