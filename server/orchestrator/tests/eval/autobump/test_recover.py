# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Crash recovery tests (#53). Fakes stand in for launchctl, Ollama and the process table."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.eval.autobump import lock, recover
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.state import State, StateStore
from orchestrator.eval.comparison_build import PINNED_ENGINE

from .fakes import FakeClock, FakeLaunchctl, FakeOllama, FakeProc

RECOMMENDED = "model-a:latest"
OLLAMA, ORCH, SIDECAR, CAND = "lbl.ollama", "lbl.orchestrator", "lbl.sidecar", "lbl.candidate"


class Notes:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    def __call__(self, reason: str) -> None:
        self.reasons.append(reason)


class Rig:
    """Everything a recovery test needs, wired under tmp_path."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        self.dir = tmp_path / "state"
        self.dir.mkdir()
        self.lock_path = self.dir / "run.lock"
        target = tmp_path / f"ollama-{PINNED_ENGINE}"
        target.mkdir()
        self.link = tmp_path / "ollama"
        self.link.symlink_to(target)
        self.clock = FakeClock()
        self.proc = FakeProc(own=100, table={100: "t100"})
        self.launchctl = FakeLaunchctl()
        self.ollama = FakeOllama(PINNED_ENGINE, [RECOMMENDED])
        self.store = StateStore(self.dir)
        self.notes = Notes()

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
            notify=self.notes,
            run=lambda *a, **k: None,  # type: ignore[arg-type,return-value]
            recommended_model=lambda: RECOMMENDED,
            ollama_label=OLLAMA,
            orchestrator_label=ORCH,
            sidecar_label=SIDECAR,
            candidate_label=CAND,
        )

    def write_lock(self, *, pid: int = 7, start: str = "t7", deadline_in: float = 3600) -> None:
        deadline = self.clock.now() + timedelta(seconds=deadline_in)
        self.lock_path.write_text(
            json.dumps(
                {
                    "pid": pid,
                    "start_time": start,
                    "phase": "window",
                    "deadline": deadline.isoformat(),
                }
            )
        )

    def stop_agents(self) -> None:
        self.store.save(State(agents_stopped=True))


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


def test_live_lock_never_cleared(rig: Rig) -> None:
    rig.write_lock()
    rig.proc.table[7] = "t7"
    rig.stop_agents()
    rig.launchctl.loaded.add(CAND)
    before = rig.lock_path.read_text()
    assert recover.recover(env=rig.env()) == "held"
    assert rig.lock_path.read_text() == before
    assert rig.launchctl.calls == []
    assert rig.store.load().agents_stopped is True
    assert rig.notes.reasons == []


def test_young_corrupt_lock_is_held(rig: Rig) -> None:
    rig.lock_path.write_text("")
    rig.stop_agents()
    assert recover.recover(env=rig.env()) == "held"
    assert rig.lock_path.exists()
    assert rig.launchctl.calls == []


def test_stale_lock_cleared_only_after_restore_succeeds(rig: Rig) -> None:
    rig.write_lock(pid=7)  # pid 7 is not in the process table: dead owner
    rig.stop_agents()
    rig.launchctl.loaded.add(CAND)
    seen: list[str] = []

    def peek(op: str, label: str) -> None:
        info = lock.read(rig.lock_path)
        assert info is not None
        assert info.pid == rig.proc.own
        seen.append(info.phase)

    rig.launchctl.on_call = peek
    assert recover.recover(env=rig.env()) == "restored"
    assert seen and set(seen) == {"restoring"}
    assert not rig.lock_path.exists()
    assert rig.store.load().agents_stopped is False
    assert rig.notes.reasons == []


def test_reused_pid_and_past_deadline_locks_are_stale(rig: Rig) -> None:
    rig.proc.table[7] = "different"
    rig.write_lock(pid=7, start="t7")
    rig.stop_agents()
    assert recover.recover(env=rig.env()) == "restored"
    rig.proc.table[7] = "t7"
    rig.write_lock(pid=7, start="t7", deadline_in=-60)
    rig.stop_agents()
    assert recover.recover(env=rig.env()) == "restored"
    assert not rig.lock_path.exists()


def test_restore_failure_keeps_lock_and_pauses(rig: Rig) -> None:
    rig.write_lock(pid=7)
    rig.stop_agents()
    rig.ollama.resident = []  # the recommended model never comes back
    assert recover.recover(env=rig.env()) == "failed"
    info = lock.read(rig.lock_path)
    assert info is not None and info.phase == "restoring"
    assert (rig.dir / "paused").read_text().strip() == "restore_failed"
    assert rig.notes.reasons == ["restore_failed"]
    assert rig.store.load().agents_stopped is True


@pytest.mark.parametrize("failing", ["stop", "start", "remove"])
def test_launchctl_failure_fails_closed(rig: Rig, failing: str) -> None:
    rig.write_lock(pid=7)
    rig.stop_agents()
    rig.launchctl.loaded |= {CAND, OLLAMA}
    rig.launchctl.fail = {failing}
    assert recover.recover(env=rig.env()) == "failed"
    assert rig.lock_path.exists()
    assert rig.notes.reasons == ["restore_failed"]


def test_wrong_version_fails(rig: Rig) -> None:
    rig.stop_agents()
    rig.ollama._version = "0.0.1"
    assert recover.recover(env=rig.env()) == "failed"
    assert rig.lock_path.exists()


def test_missing_link_fails(rig: Rig) -> None:
    rig.stop_agents()
    rig.link.unlink()
    assert recover.recover(env=rig.env()) == "failed"
    assert rig.notes.reasons == ["restore_failed"]


def test_notify_failure_does_not_mask_the_pause(rig: Rig) -> None:
    rig.stop_agents()
    rig.ollama.resident = []

    def boom(reason: str) -> None:
        raise OSError("down")

    env = rig.env()
    object.__setattr__(env, "notify", boom)
    assert recover.recover(env=env) == "failed"
    assert (rig.dir / "paused").exists()


def test_agents_stopped_flag_with_dead_owner_restores_live_set(rig: Rig) -> None:
    rig.write_lock(pid=7)
    rig.stop_agents()
    assert recover.recover(env=rig.env()) == "restored"
    started = {label for op, label in rig.launchctl.calls if op == "start"}
    assert started == {OLLAMA, ORCH, SIDECAR}
    assert rig.launchctl.loaded >= {OLLAMA, ORCH, SIDECAR}
    ops = rig.launchctl.calls
    assert ops.index(("start", OLLAMA)) < ops.index(("start", ORCH))


def test_agents_stopped_flag_without_a_lock_restores(rig: Rig) -> None:
    rig.stop_agents()
    assert recover.recover(env=rig.env()) == "restored"
    assert rig.store.load().agents_stopped is False
    assert not rig.lock_path.exists()


def test_loaded_candidate_job_is_removed(rig: Rig) -> None:
    rig.launchctl.loaded.add(CAND)
    assert recover.recover(env=rig.env()) == "restored"
    assert ("remove", CAND) in rig.launchctl.calls
    assert CAND not in rig.launchctl.loaded
    assert not rig.lock_path.exists()


def test_running_ollama_agent_is_restarted_on_the_link_target(rig: Rig) -> None:
    rig.stop_agents()
    rig.launchctl.loaded |= {OLLAMA, ORCH}
    assert recover.recover(env=rig.env()) == "restored"
    ops = rig.launchctl.calls
    assert ops.index(("stop", OLLAMA)) < ops.index(("start", OLLAMA))
    assert ("kickstart", ORCH) in ops


def test_nothing_to_do_is_a_noop(rig: Rig) -> None:
    assert recover.recover(env=rig.env()) == "nothing_to_do"
    assert rig.launchctl.calls == []
    assert not rig.lock_path.exists()
    assert not (rig.dir / "paused").exists()


def test_second_run_is_a_noop(rig: Rig) -> None:
    rig.write_lock(pid=7)
    rig.stop_agents()
    assert recover.recover(env=rig.env()) == "restored"
    calls = list(rig.launchctl.calls)
    assert recover.recover(env=rig.env()) == "nothing_to_do"
    assert rig.launchctl.calls == calls


def test_failed_restore_is_retried_by_the_next_run(rig: Rig) -> None:
    rig.stop_agents()
    rig.ollama.resident = []
    assert recover.recover(env=rig.env()) == "failed"
    # The failed run's own lock names this process; once it has exited the lock is stale.
    rig.proc.table.pop(100)
    rig.proc.own = 200
    rig.proc.table[200] = "t200"
    rig.ollama.resident = [RECOMMENDED]
    assert recover.recover(env=rig.env()) == "restored"
    assert not rig.lock_path.exists()


@pytest.mark.parametrize("label", [ORCH, SIDECAR])
def test_kickstart_failure_fails_closed(rig: Rig, label: str) -> None:
    rig.write_lock(pid=7)
    rig.stop_agents()
    rig.launchctl.loaded.add(label)
    rig.launchctl.fail = {"kickstart"}
    assert recover.recover(env=rig.env()) == "failed"
    info = lock.read(rig.lock_path)
    assert info is not None and info.phase == "restoring"
    assert (rig.dir / "paused").read_text().strip() == "restore_failed"
    assert rig.notes.reasons == ["restore_failed"]
    assert rig.store.load().agents_stopped is True


def test_corrupt_state_still_restores_and_is_not_rewritten(rig: Rig) -> None:
    rig.store.path.write_text("not json")
    assert recover.recover(env=rig.env()) == "restored"
    assert rig.store.path.read_text() == "not json"
    assert not rig.lock_path.exists()
    assert {label for op, label in rig.launchctl.calls if op == "start"} == {OLLAMA, ORCH, SIDECAR}
