# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Measurement window tests (#53, spec section 4). Fakes stand in for everything outside."""

from __future__ import annotations

import concurrent.futures
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump import lock, window
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.state import StateStore, paused
from orchestrator.eval.autobump.window import SuiteFailed, run_window
from orchestrator.eval.types import EvalReport

from .fakes import FakeClock, FakeProc
from .fakes_window import EngineOllama, SamplerRunner, WindowLaunchctl

RECOMMENDED = "model-a:latest"
OLLAMA, ORCH, SIDECAR, CAND = "lbl.ollama", "lbl.orchestrator", "lbl.sidecar", "lbl.candidate"
LIVE, CANDIDATE = "0.41.1", "0.41.2"
MakeReport = Callable[..., EvalReport]


def make_cfg() -> Config:
    return Config(
        enabled=True,
        auto_merge=False,
        shadow_runs_required=2,
        min_release_age_days=7,
        overall_margin_points=2.0,
        dimension_margin_points=5.0,
        safety_max_draw_loss=0,
        memory_ratio=1.10,
        memory_ceiling_fraction=0.85,
        swap_growth_gib=1.0,
        window_deadline_local="07:00",
        suite_timeout_minutes=90,
    )


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        self.dir = tmp_path / "state"
        self.dir.mkdir()
        self.lock_path = self.dir / "run.lock"
        target = tmp_path / f"ollama-{LIVE}"
        target.mkdir()
        self.link = tmp_path / "ollama"
        self.link.symlink_to(target)
        self.install = tmp_path / f"ollama-{CANDIDATE}"
        self.clock = FakeClock()
        self.proc = FakeProc(own=100, table={100: "t100"})
        self.events: list[str] = []
        self.launchctl = WindowLaunchctl(
            loaded={OLLAMA, ORCH, SIDECAR},
            on_call=lambda op, label: self.events.append(f"{op}:{label}"),
        )
        self.ollama = EngineOllama(LIVE, CANDIDATE, self.launchctl, CAND, [RECOMMENDED])
        self.store = StateStore(self.dir)
        self.notes: list[str] = []
        self.runner = SamplerRunner()

    def env(self) -> AutobumpEnv:
        return AutobumpEnv(
            state=self.store,
            state_dir=self.dir,
            lock_path=self.lock_path,
            launchctl=self.launchctl,  # type: ignore[arg-type]
            ollama=self.ollama,  # type: ignore[arg-type]
            proc=self.proc,
            clock=self.clock,
            link_path=self.link,
            notify=self.notes.append,
            run=self.runner,
            recommended_model=lambda: RECOMMENDED,
            ollama_label=OLLAMA,
            orchestrator_label=ORCH,
            sidecar_label=SIDECAR,
            candidate_label=CAND,
        )

    def go(
        self,
        suite: Callable[[str, str], EvalReport],
        models: list[str],
        **kwargs: object,
    ) -> window.WindowResult:
        kwargs.setdefault("live_env", {"OLLAMA_KEEP_ALIVE": "-1"})
        return run_window(
            env=self.env(),
            cfg=make_cfg(),
            version=CANDIDATE,
            install_path=self.install,
            models=models,
            suite=suite,
            now=self.clock.now,
            **kwargs,  # type: ignore[arg-type]
        )


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


class Suite:
    """A scripted `SuiteRunner`: a model's failures are consumed in order."""

    def __init__(self, make_report: MakeReport, fails: dict[str, int] | None = None) -> None:
        self.make_report = make_report
        self.fails = dict(fails or {})
        self.calls: list[tuple[str, str]] = []
        self.on_call: Callable[[str], None] | None = None

    def __call__(self, model: str, host_label: str) -> EvalReport:
        self.calls.append((model, host_label))
        if self.on_call:
            self.on_call(model)
        if self.fails.get(model, 0) > 0:
            self.fails[model] -= 1
            raise SuiteFailed("incomplete")
        return self.make_report(model, {"safety": 1.0}, host_label=host_label)


def test_normal_run_restores_in_order(rig: Rig, make_report: MakeReport) -> None:
    suite = Suite(make_report)
    result = rig.go(suite, [RECOMMENDED, "model-b:latest"])
    assert result.aborted is None
    assert [r.model_tag for r in result.reports] == [RECOMMENDED, "model-b:latest"]
    assert [a.attempts for a in result.attempts] == [1, 1]
    assert all(a.report_complete and not a.deadline_hit for a in result.attempts)
    assert result.attempts[0].peak_footprint_bytes == 512 * 1024 * 1024
    assert result.attempts[0].memory_source == "footprint"
    assert suite.calls[0][1] == f"reference:mini-ollama-{CANDIDATE}"
    label, binary, env = rig.launchctl.submitted[0]
    assert (label, binary) == (CAND, str(rig.install / "bin" / "ollama"))
    assert env == {"OLLAMA_KEEP_ALIVE": "-1"}
    ev = rig.events
    stops = [ev.index(f"stop:{x}") for x in (ORCH, SIDECAR, OLLAMA)]
    assert stops == sorted(stops)
    assert ev.index(f"submit:{CAND}") > stops[-1]
    assert ev.index(f"remove:{CAND}") > ev.index(f"submit:{CAND}")
    starts = [ev.index(f"start:{x}") for x in (OLLAMA,)]
    assert starts[0] > ev.index(f"remove:{CAND}")
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()
    assert rig.store.load().agents_stopped is False
    assert not paused(rig.dir)


def test_recommended_model_runs_first(rig: Rig, make_report: MakeReport) -> None:
    suite = Suite(make_report)
    rig.go(suite, ["model-b:latest", RECOMMENDED, "model-c:latest"])
    assert [m for m, _ in suite.calls] == [RECOMMENDED, "model-b:latest", "model-c:latest"]


def test_suite_failure_then_retry_records_two_attempts(rig: Rig, make_report: MakeReport) -> None:
    suite = Suite(make_report, {RECOMMENDED: 1})
    result = rig.go(suite, [RECOMMENDED])
    assert len(result.reports) == 1
    assert result.attempts[0].attempts == 2
    assert result.attempts[0].report_complete


def test_double_failure_stops_model_and_reports(rig: Rig, make_report: MakeReport) -> None:
    suite = Suite(make_report, {RECOMMENDED: 5})
    result = rig.go(suite, [RECOMMENDED, "model-b:latest"])
    assert [m for m, _ in suite.calls] == [RECOMMENDED, RECOMMENDED, "model-b:latest"]
    assert [r.model_tag for r in result.reports] == ["model-b:latest"]
    first = result.attempts[0]
    assert (first.model, first.attempts, first.report_complete) == (RECOMMENDED, 2, False)
    assert result.aborted == "models_failed"
    assert result.missing_models == [RECOMMENDED]
    assert result.completed_models == ["model-b:latest"]
    assert not rig.lock_path.exists()


def test_deadline_aborts_and_restores(rig: Rig, make_report: MakeReport) -> None:
    rig.clock.advance(hours=5, minutes=20)  # 05:50, so one 80 minute attempt crosses 07:00
    suite = Suite(make_report)
    suite.on_call = lambda m: rig.clock.advance(minutes=80) if m == RECOMMENDED else None
    result = rig.go(suite, [RECOMMENDED, "model-b:latest", "model-c:latest"])
    assert result.aborted == "deadline"
    assert [m for m, _ in suite.calls] == [RECOMMENDED]
    assert [r.model_tag for r in result.reports] == [RECOMMENDED]
    assert result.missing_models == ["model-b:latest", "model-c:latest"]
    assert not result.finished_late
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()


def test_deadline_hit_by_failing_attempt_is_recorded(rig: Rig, make_report: MakeReport) -> None:
    suite = Suite(make_report, {RECOMMENDED: 1})
    suite.on_call = lambda m: rig.clock.advance(hours=7)
    result = rig.go(suite, [RECOMMENDED])
    assert result.aborted == "deadline"
    assert result.attempts[0].deadline_hit
    assert not result.attempts[0].report_complete
    assert result.reports == []


def test_attempt_past_the_suite_timeout_counts_as_failed(rig: Rig, make_report: MakeReport) -> None:
    suite = Suite(make_report)
    suite.on_call = lambda m: rig.clock.advance(minutes=91) if len(suite.calls) == 1 else None
    result = rig.go(suite, [RECOMMENDED])
    assert result.attempts[0].attempts == 2
    assert len(result.reports) == 1


def test_candidate_wrong_version_restores_and_aborts(rig: Rig, make_report: MakeReport) -> None:
    rig.ollama.candidate = "0.0.1"
    suite = Suite(make_report)
    result = rig.go(suite, [RECOMMENDED])
    assert result.aborted == "candidate_version"
    assert result.missing_models == [RECOMMENDED]
    assert suite.calls == []
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()


def test_restore_runs_when_suite_raises(rig: Rig, make_report: MakeReport) -> None:
    def boom(model: str, host_label: str) -> EvalReport:
        raise ValueError("bug")

    with pytest.raises(ValueError):
        rig.go(boom, [RECOMMENDED])
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()
    assert rig.store.load().agents_stopped is False


def test_agents_fail_to_restart_retries_three_times_then_pauses(
    rig: Rig, make_report: MakeReport
) -> None:
    starts: list[str] = []

    def hook(op: str, label: str) -> None:
        if op == "start" and label == ORCH:
            starts.append(label)
            raise RuntimeError("launchctl start failed (5)")

    rig.launchctl.on_call = hook
    result = rig.go(Suite(make_report), [RECOMMENDED])
    assert len(starts) == 3
    assert result.aborted == "restart_failed"
    assert paused(rig.dir)
    assert (rig.dir / "paused").read_text().strip() == "restart_failed"
    assert rig.notes == ["restart_failed"]
    assert rig.lock_path.exists()
    assert lock.read(rig.lock_path).phase == "restoring"  # type: ignore[union-attr]
    assert rig.store.load().agents_stopped is True


def test_second_start_blocked_by_lock(rig: Rig, make_report: MakeReport) -> None:
    held = lock.acquire(
        rig.lock_path,
        phase="window",
        deadline=rig.clock.now() + timedelta(hours=1),
        proc=rig.proc,
    )
    suite = Suite(make_report)
    with pytest.raises(lock.LockHeld):
        rig.go(suite, [RECOMMENDED])
    assert rig.events == []
    assert suite.calls == []
    assert rig.lock_path.exists()
    held.release()


def test_settings_mismatch_refuses_before_stopping_anything(
    rig: Rig, make_report: MakeReport
) -> None:
    bad = make_report("m", {"safety": 1.0}, suite_version="v0")
    suite = Suite(make_report)
    with pytest.raises(window.SettingsMismatch):
        rig.go(suite, [RECOMMENDED], references=[bad])
    assert rig.events == []
    assert not rig.lock_path.exists()
    assert rig.store.load().agents_stopped is False


def test_lock_phase_is_window_during_the_run(rig: Rig, make_report: MakeReport) -> None:
    seen: list[str] = []

    def peek(model: str) -> None:
        info = lock.read(rig.lock_path)
        assert info is not None
        seen.append(info.phase)
        assert rig.store.load().agents_stopped is True

    suite = Suite(make_report)
    suite.on_call = peek
    rig.go(suite, [RECOMMENDED])
    assert seen == ["window"]


class TestInProcessScratchHome:
    """In-process run with HOME monkeypatched to a scratch directory (no subprocess)."""

    def test_home_is_scratch_and_run_completes(
        self, rig: Rig, make_report: MakeReport, tmp_path: Path
    ) -> None:
        print("HOME", os.environ["HOME"])
        assert Path(os.environ["HOME"]).is_relative_to(tmp_path)
        result = rig.go(Suite(make_report), [RECOMMENDED])
        assert result.aborted is None
        assert all(call[0] in ("pgrep", "footprint", "sysctl", "ps") for call in rig.runner.calls)


class SteppingClock(FakeClock):
    """A `FakeClock` whose sleep also runs a hook, so a test can react to elapsed polls."""

    def __init__(self) -> None:
        super().__init__()
        self.sleeps = 0
        self.on_sleep: Callable[[int], None] | None = None

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self.sleeps)


class Blocking:
    """A suite that blocks until released (or 20 s of real time, so no thread outlives a test)."""

    def __init__(self, make_report: MakeReport) -> None:
        self.make_report = make_report
        self.release = threading.Event()
        self.calls = 0
        self.slow_wake = 0.0  # a deliberate real delay after release: a thread slow to wake up

    def __call__(self, model: str, host_label: str) -> EvalReport:
        self.calls += 1
        self.release.wait(20)
        time.sleep(self.slow_wake)
        return self.make_report(model, {"safety": 1.0}, host_label=host_label)


def pgreps(rig: Rig) -> int:
    return sum(1 for c in rig.runner.calls if c[0] == "pgrep")


@pytest.fixture(autouse=True)
def patient_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """A suite that returns at once is waited for until it does: no real-time cutoff to race.

    The first wait ends the moment the attempt does, so a long bound costs nothing; only a
    blocked suite (see `no_grace`) needs the bound to be zero.
    """
    monkeypatch.setattr(window, "START_GRACE_SECONDS", 120.0)


@pytest.fixture
def no_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blocking suite needs no real-time grace for its thread to start."""
    monkeypatch.setattr(window, "START_GRACE_SECONDS", 0.0)


@pytest.mark.usefixtures("no_grace")
@pytest.mark.parametrize("slow_wake", [0.0, 0.3])
def test_sampling_cadence_follows_the_injected_clock(
    rig: Rig, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch, slow_wake: float
) -> None:
    clock = SteppingClock()
    rig.clock = clock
    suite = Blocking(make_report)
    suite.slow_wake = slow_wake
    futures: list[Future[EvalReport]] = []
    real_start = window._start_attempt

    def capture(*args: Any) -> Future[EvalReport]:
        futures.append(real_start(*args))
        return futures[-1]

    monkeypatch.setattr(window, "_start_attempt", capture)

    def on_sleep(n: int) -> None:
        if n == 6:
            suite.release.set()
            # Wait for the attempt itself, not the clock: the fake clock must never outrun
            # a real thread, or a slow wake-up looks like a 90 minute timeout.
            concurrent.futures.wait(futures, timeout=60)

    clock.on_sleep = on_sleep
    result = rig.go(suite, [RECOMMENDED])
    assert result.aborted is None
    assert pgreps(rig) >= 6
    assert clock.sleeps == 6  # exactly one poll per 2 seconds, none after the attempt ended


@pytest.mark.usefixtures("no_grace")
def test_attempt_past_ninety_minutes_is_abandoned_and_the_window_ends(
    rig: Rig, make_report: MakeReport
) -> None:
    rig.clock = SteppingClock()
    suite = Blocking(make_report)
    try:
        result = rig.go(suite, [RECOMMENDED, "model-b:latest"])
    finally:
        suite.release.set()
    assert suite.calls == 1  # a stuck call may still hold the engine: no retry, no next model
    assert result.aborted == "suite_timeout"
    assert result.attempts[0].attempts == 1
    assert not result.attempts[0].report_complete
    assert result.missing_models == [RECOMMENDED, "model-b:latest"]
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()


@pytest.mark.usefixtures("no_grace")
def test_deadline_during_an_attempt_abandons_it(rig: Rig, make_report: MakeReport) -> None:
    clock = SteppingClock()
    clock.advance(hours=5, minutes=50)  # 06:20: the 07:00 deadline is 40 minutes away
    rig.clock = clock
    suite = Blocking(make_report)
    try:
        result = rig.go(suite, [RECOMMENDED])
    finally:
        suite.release.set()
    assert result.aborted == "deadline"
    assert result.attempts[0].deadline_hit
    assert not result.attempts[0].report_complete
    assert result.missing_models == [RECOMMENDED]


def test_deadline_after_the_last_model_is_finished_late_not_aborted(
    rig: Rig, make_report: MakeReport
) -> None:
    rig.clock.advance(hours=5, minutes=20)
    suite = Suite(make_report)
    suite.on_call = lambda m: rig.clock.advance(minutes=80)
    result = rig.go(suite, [RECOMMENDED])
    assert result.aborted is None
    assert result.finished_late
    assert result.missing_models == []
    assert result.completed_models == [RECOMMENDED]


def test_complete_run_reports_nothing_missing(rig: Rig, make_report: MakeReport) -> None:
    result = rig.go(Suite(make_report), [RECOMMENDED, "model-b:latest"])
    assert result.missing_models == []
    assert result.completed_models == [RECOMMENDED, "model-b:latest"]
    assert not result.finished_late


def test_live_env_is_filtered_at_the_boundary(rig: Rig, make_report: MakeReport) -> None:
    rig.go(
        Suite(make_report),
        [RECOMMENDED],
        live_env={
            "OLLAMA_KEEP_ALIVE": "-1",
            "OLLAMA_API_KEY": "x",
            "GITHUB_TOKEN": "x",
            "AWS_SECRET": "x",
            "HOME": "/h",
        },
    )
    assert rig.launchctl.submitted[0][2] == {"OLLAMA_KEEP_ALIVE": "-1", "HOME": "/h"}


def test_tree_pids_match_the_exact_binary_and_skip_this_process(
    rig: Rig, make_report: MakeReport
) -> None:
    rig.runner.pgrep_output = "100\n4243\n"  # 100 is this process in the rig
    rig.go(Suite(make_report), [RECOMMENDED])
    pg = next(c for c in rig.runner.calls if c[0] == "pgrep")
    assert pg[1] == "-f"
    assert pg[2] == f"^{re.escape(str(rig.install / 'bin' / 'ollama'))}( |$)"
    fp = [c for c in rig.runner.calls if c[0] == "footprint"]
    assert fp and all(c[2] == "4243" for c in fp)


class TestRealSubprocessUnderScratchHome:
    """A real child under `env -i HOME=<scratch>`: HOME is printed first and is the scratch."""

    def test_child_sees_only_the_scratch_home(self, tmp_path: Path) -> None:
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        print("HOME", scratch)
        out = subprocess.run(
            [
                "/usr/bin/env",
                "-i",
                f"HOME={scratch}",
                sys.executable,
                "-I",
                "-c",
                "import os; print(os.environ['HOME']); print(sorted(os.environ))",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        assert out[0] == str(scratch)
        assert "PATH" not in out[1]

    def test_window_env_filter_runs_under_the_scratch_environment(self, tmp_path: Path) -> None:
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        code = (
            "import os; "
            "from orchestrator.eval.autobump.services import filter_live_env; "
            "os.environ['OLLAMA_API_KEY']='x'; os.environ['OLLAMA_HOST']='h'; "
            "print(os.environ['HOME']); print(sorted(filter_live_env(os.environ)))"
        )
        out = subprocess.run(
            ["/usr/bin/env", "-i", f"HOME={scratch}", sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        assert out[0] == str(scratch)
        assert out[1] == "['HOME', 'OLLAMA_HOST']"


@pytest.mark.usefixtures("no_grace")
@pytest.mark.parametrize("stuck", ["timeout", "deadline"])
def test_abandon_hook_runs_before_the_restore(
    rig: Rig, make_report: MakeReport, stuck: str
) -> None:
    clock = SteppingClock()
    if stuck == "deadline":
        clock.advance(hours=5, minutes=50)
    rig.clock = clock
    suite = Blocking(make_report)
    try:
        result = rig.go(suite, [RECOMMENDED], abandon=lambda: rig.events.append("abandon"))
    finally:
        suite.release.set()
    assert result.aborted == ("suite_timeout" if stuck == "timeout" else "deadline")
    assert rig.events.count("abandon") == 1
    assert rig.events.index("abandon") < rig.events.index(f"remove:{CAND}")
    assert rig.events.index("abandon") < rig.events.index(f"start:{OLLAMA}")


@pytest.mark.usefixtures("no_grace")
def test_abandon_hook_exception_does_not_stop_the_restore(
    rig: Rig, make_report: MakeReport
) -> None:
    rig.clock = SteppingClock()
    suite = Blocking(make_report)

    def broken() -> None:
        raise RuntimeError("cannot kill")

    try:
        result = rig.go(suite, [RECOMMENDED], abandon=broken)
    finally:
        suite.release.set()
    assert result.aborted == "suite_timeout"
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()


def test_abandon_hook_is_not_called_on_a_normal_run(rig: Rig, make_report: MakeReport) -> None:
    rig.go(Suite(make_report), [RECOMMENDED], abandon=lambda: rig.events.append("abandon"))
    assert "abandon" not in rig.events


def test_usable_is_the_single_gate(rig: Rig, make_report: MakeReport) -> None:
    assert rig.go(Suite(make_report), [RECOMMENDED]).usable
    assert not rig.go(Suite(make_report, {RECOMMENDED: 5}), [RECOMMENDED]).usable
    rig.clock.advance(hours=5, minutes=20)
    suite = Suite(make_report)
    suite.on_call = lambda m: rig.clock.advance(minutes=80)
    late = rig.go(suite, [RECOMMENDED])
    assert late.aborted is None and late.missing_models == [] and late.finished_late
    assert not late.usable
    assert not window.WindowResult().usable


def test_system_exit_in_the_worker_is_a_failed_attempt_and_restore_runs(
    rig: Rig, make_report: MakeReport
) -> None:
    calls = {"n": 0}

    def exits(model: str, host_label: str) -> EvalReport:
        calls["n"] += 1
        raise SystemExit(3)

    result = rig.go(exits, [RECOMMENDED])
    assert calls["n"] == 2
    assert result.attempts[0].attempts == 2 and not result.attempts[0].report_complete
    assert result.aborted == "models_failed"
    assert rig.launchctl.loaded == {OLLAMA, ORCH, SIDECAR}
    assert not rig.lock_path.exists()


def test_window_adopts_a_held_lock_and_releases_only_what_it_acquired(
    rig: Rig, make_report: MakeReport
) -> None:
    handle = lock.acquire(
        rig.lock_path,
        phase="finishing",
        deadline=rig.clock.now() + timedelta(hours=12),
        proc=rig.proc,
    )
    phases: list[str | None] = []

    def peek(op: str, label: str) -> None:
        info = lock.read(rig.lock_path)
        phases.append(info.phase if info else None)

    rig.launchctl.on_call = peek
    result = rig.go(Suite(make_report), [RECOMMENDED], lock=handle)
    assert result.aborted is None
    assert phases and None not in phases  # the file never disappeared mid-run
    assert rig.lock_path.exists()  # the caller owns it and releases it
    handle.release()
    assert not rig.lock_path.exists()


def test_window_with_a_lost_adopted_lock_touches_nothing(rig: Rig, make_report: MakeReport) -> None:
    handle = lock.acquire(
        rig.lock_path,
        phase="finishing",
        deadline=rig.clock.now() + timedelta(hours=12),
        proc=rig.proc,
    )
    rig.lock_path.unlink()
    with pytest.raises(lock.LockHeld):
        rig.go(Suite(make_report), [RECOMMENDED], lock=handle)
    assert rig.launchctl.calls == []
