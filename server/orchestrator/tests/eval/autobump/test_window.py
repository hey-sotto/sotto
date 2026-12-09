# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Measurement window tests (#53, spec section 4). Fakes stand in for everything outside."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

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
        return run_window(
            env=self.env(),
            cfg=make_cfg(),
            version=CANDIDATE,
            install_path=self.install,
            models=models,
            suite=suite,
            now=self.clock.now,
            live_env={"OLLAMA_KEEP_ALIVE": "-1"},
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
    assert result.aborted is None
    assert not rig.lock_path.exists()


def test_deadline_aborts_and_restores(rig: Rig, make_report: MakeReport) -> None:
    rig.clock.advance(hours=5, minutes=20)  # 05:50, so one 80 minute attempt crosses 07:00
    suite = Suite(make_report)
    suite.on_call = lambda m: rig.clock.advance(minutes=80) if m == RECOMMENDED else None
    result = rig.go(suite, [RECOMMENDED, "model-b:latest", "model-c:latest"])
    assert result.aborted == "deadline"
    assert [m for m, _ in suite.calls] == [RECOMMENDED]
    assert [r.model_tag for r in result.reports] == [RECOMMENDED]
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


class TestUnderScratchHome:
    """The window never reads the real HOME: it is pinned to a scratch directory."""

    def test_home_is_scratch_and_run_completes(
        self, rig: Rig, make_report: MakeReport, tmp_path: Path
    ) -> None:
        print("HOME", os.environ["HOME"])
        assert Path(os.environ["HOME"]).is_relative_to(tmp_path)
        result = rig.go(Suite(make_report), [RECOMMENDED])
        assert result.aborted is None
        assert all(call[0] in ("pgrep", "footprint", "sysctl", "ps") for call in rig.runner.calls)
