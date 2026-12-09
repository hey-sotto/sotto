# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Switcher and rollback tests (#53). No real launchctl, Ollama, HOME or network."""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.eval.autobump import lock, switcher
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.state import InstalledInfo, State, clear_paused, set_paused
from orchestrator.eval.comparison_build import PINNED_ENGINE

from .fakes_switch import (
    CAND,
    NEW,
    NEWER,
    OLD,
    OLLAMA,
    ORCH,
    PREV,
    RECOMMENDED,
    SwitchRig,
    make_cfg,
)


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SwitchRig:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return SwitchRig(tmp_path)


def run_switch(rig: SwitchRig, *, enabled: bool = True, probe: object | None = ...) -> object:
    return switcher.switch(
        env=rig.env(),
        cfg=make_cfg(enabled),
        pin_reader=rig.pin_reader,
        clock=rig.clock,
        probe=rig if probe is ... else probe,  # type: ignore[arg-type]
    )


def paused_text(rig: SwitchRig) -> str | None:
    path = rig.dir / "paused"
    return path.read_text().strip() if path.exists() else None


def stand_down_recover(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(switcher, "recover", lambda *, env: "nothing_to_do")


def test_success(rig: SwitchRig) -> None:
    result = run_switch(rig)
    assert (result.outcome, result.version) == ("switched", NEW)
    assert rig.link_version() == NEW
    kicks = [c for c in rig.launchctl.calls if c[0] == "kickstart"]
    assert kicks == [("kickstart", OLLAMA), ("kickstart", ORCH)]
    assert rig.store.load().extra["previous_engine"] == OLD
    assert paused_text(rig) is None
    assert rig.notes.reasons == []
    assert rig.resolved == ["switched"]
    assert not (rig.dir / "switch.lock").exists()


def test_version_mismatch_after_restart_rolls_back(rig: SwitchRig) -> None:
    rig.reports[NEW] = OLD
    result = run_switch(rig)
    assert result.outcome == "rolled_back"
    assert rig.link_version() == OLD
    assert paused_text(rig) == "switch_failed"
    assert rig.notes.reasons == ["switch_failed"]
    kicks = [c for c in rig.launchctl.calls if c[0] == "kickstart"]
    assert kicks == [("kickstart", OLLAMA), ("kickstart", ORCH)] * 2
    assert not (rig.dir / "switch.lock").exists()


def test_model_not_resident_rolls_back(rig: SwitchRig) -> None:
    rig.resident_for[NEW] = []
    started = rig.clock.now()
    result = run_switch(rig)
    assert result.outcome == "rolled_back"
    assert rig.link_version() == OLD
    assert rig.clock.now() - started >= timedelta(minutes=10)
    assert paused_text(rig) == "switch_failed"


def test_health_failure_rolls_back_and_pauses(rig: SwitchRig) -> None:
    rig.health_for[NEW] = False
    result = run_switch(rig)
    assert (result.outcome, rig.link_version()) == ("rolled_back", OLD)
    assert paused_text(rig) == "switch_failed"
    assert rig.notes.reasons == ["switch_failed"]


def test_completion_failure_rolls_back(rig: SwitchRig) -> None:
    rig.token_for[NEW] = False
    assert run_switch(rig).outcome == "rolled_back"
    assert rig.link_version() == OLD


def test_failed_rollback_pauses_with_rollback_failed(rig: SwitchRig) -> None:
    rig.health_for[NEW] = False
    rig.reports[OLD] = "0.0.1"
    result = run_switch(rig)
    assert result.outcome == "failed"
    assert paused_text(rig) == "rollback_failed"
    assert rig.notes.reasons == ["rollback_failed"]
    assert rig.link_version() == OLD


def test_restart_error_rolls_back(rig: SwitchRig) -> None:
    def boom(op: str, label: str) -> None:
        if op == "kickstart" and label == ORCH and rig.link_version() == NEW:
            raise RuntimeError("launchctl kickstart failed (1)")

    rig.hook_extra = boom
    result = run_switch(rig)
    assert result.outcome == "rolled_back"
    assert rig.link_version() == OLD


def test_pin_version_not_installed_is_noop(rig: SwitchRig) -> None:
    rig.pin = NEWER
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "not_installed")
    assert rig.link_version() == OLD
    assert rig.launchctl.calls == []


def test_installed_but_not_evaluated_is_noop(rig: SwitchRig) -> None:
    rig.store.save(State(installed={NEW: InstalledInfo(True, False, 12)}))
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "not_evaluated")
    rig.store.save(State(installed={NEW: InstalledInfo(True, True, None)}))
    assert run_switch(rig).reason == "not_evaluated"
    rig.store.save(State(installed={NEW: InstalledInfo(False, True, 12)}))
    assert run_switch(rig).reason == "not_evaluated"
    rig.store.save(State())
    assert run_switch(rig).reason == "not_evaluated"
    assert rig.link_version() == OLD


@pytest.mark.parametrize("resident", [["other:1b"], [RECOMMENDED, "other:1b"]])
def test_other_model_resident_is_noop(rig: SwitchRig, resident: list[str]) -> None:
    rig.ollama.resident = resident
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "other_model_resident")
    assert rig.link_version() == OLD


def test_repeated_run_is_noop(rig: SwitchRig) -> None:
    assert run_switch(rig).outcome == "switched"
    calls = list(rig.launchctl.calls)
    again = run_switch(rig)
    assert (again.outcome, again.reason) == ("noop", "up_to_date")
    assert rig.launchctl.calls == calls


def test_link_never_absent_during_swap(rig: SwitchRig, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real_replace = os.replace

    def check() -> None:
        assert rig.link.is_symlink()
        assert rig.link.resolve(strict=True).is_dir()
        seen.append(rig.link_version())

    def watching_replace(src, dst, *a, **k):  # type: ignore[no-untyped-def]
        if Path(dst) == rig.link:
            check()
            assert Path(src).is_symlink()
        real_replace(src, dst, *a, **k)
        if Path(dst) == rig.link:
            check()

    monkeypatch.setattr(os, "replace", watching_replace)
    rig.hook_extra = lambda op, label: check()
    assert run_switch(rig).outcome == "switched"
    assert seen[0] == OLD and NEW in seen
    assert not [p for p in rig.root.iterdir() if p.is_symlink() and p != rig.link]


def test_link_never_absent_during_rollback(rig: SwitchRig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.health_for[NEW] = False
    real_replace = os.replace
    bad: list[str] = []

    def watching_replace(src, dst, *a, **k):  # type: ignore[no-untyped-def]
        if Path(dst) == rig.link and not rig.link.resolve().exists():
            bad.append("before")
        real_replace(src, dst, *a, **k)
        if Path(dst) == rig.link and not rig.link.resolve().exists():
            bad.append("after")

    monkeypatch.setattr(os, "replace", watching_replace)
    assert run_switch(rig).outcome == "rolled_back"
    assert bad == []


def write_run_lock(rig: SwitchRig, *, pid: int = 7, start: str = "t7") -> None:
    rig.proc.table[7] = "t7"
    deadline = rig.clock.now() + timedelta(hours=1)
    (rig.dir / "run.lock").write_text(
        json.dumps(
            {"pid": pid, "start_time": start, "phase": "window", "deadline": deadline.isoformat()}
        )
    )


def test_interlock_weekly_lock_held(rig: SwitchRig) -> None:
    write_run_lock(rig)
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "weekly_lock")
    assert rig.link_version() == OLD
    assert rig.launchctl.calls == []
    assert (rig.dir / "run.lock").exists()


def test_interlock_agents_stopped_flag(rig: SwitchRig, monkeypatch: pytest.MonkeyPatch) -> None:
    stand_down_recover(monkeypatch)
    rig.store.save(State(agents_stopped=True, installed={NEW: InstalledInfo(True, True, 12)}))
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "agents_stopped")
    assert rig.link_version() == OLD


def test_interlock_candidate_job_loaded_with_no_state_file(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_down_recover(monkeypatch)
    (rig.dir / "state.json").unlink()
    rig.launchctl.loaded.add(CAND)
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "candidate_loaded")
    assert rig.link_version() == OLD


def test_candidate_job_loaded_is_repaired_by_recover_first(rig: SwitchRig) -> None:
    rig.launchctl.loaded.add(CAND)
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "recovered")
    assert CAND not in rig.launchctl.loaded
    assert rig.link_version() == OLD


def test_recover_failure_stands_down(rig: SwitchRig) -> None:
    rig.launchctl.loaded.add(CAND)
    rig.launchctl.fail.add("remove")
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "recover_failed")
    assert rig.link_version() == OLD


def test_interlock_candidate_serving_with_link_on_old_version(rig: SwitchRig) -> None:
    rig.ollama._version = "0.41.9"
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "candidate_serving")
    assert rig.link_version() == OLD
    assert rig.launchctl.calls == []


def test_unreachable_engine_stands_down(rig: SwitchRig) -> None:
    def down() -> str:
        raise OSError("refused")

    rig.ollama.version = down  # type: ignore[method-assign]
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "engine_unreachable")


def test_run_refuses_to_start_while_switch_lock_live(rig: SwitchRig) -> None:
    observed: dict[str, object] = {}

    def during(op: str, label: str) -> None:
        if "info" in observed:
            return
        path = rig.dir / "switch.lock"
        info = lock.read(path)
        observed["info"] = info
        observed["stale"] = lock.is_stale(info, now=rig.clock.now(), proc=rig.proc)
        with pytest.raises(lock.LockHeld):
            lock.acquire(
                path, phase="window", deadline=rig.clock.now() + timedelta(hours=1), proc=rig.proc
            )
        observed["second"] = run_switch(rig)

    rig.hook_extra = during
    assert run_switch(rig).outcome == "switched"
    info = observed["info"]
    assert info.phase == "switching" and not observed["stale"]  # type: ignore[attr-defined]
    assert (observed["second"].outcome, observed["second"].reason) == ("noop", "switch_lock")  # type: ignore[attr-defined]
    assert not (rig.dir / "switch.lock").exists()


def test_interlock_paused(rig: SwitchRig, caplog: pytest.LogCaptureFixture) -> None:
    set_paused(rig.dir, "manual")
    with caplog.at_level(logging.INFO, logger=switcher.__name__):
        result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "paused")
    assert rig.link_version() == OLD
    assert rig.launchctl.calls == []
    assert any("paused" in r.getMessage() for r in caplog.records)


def test_enabled_false_stands_down(rig: SwitchRig) -> None:
    result = run_switch(rig, enabled=False)
    assert (result.outcome, result.reason) == ("noop", "disabled")
    assert rig.link_version() == OLD
    assert rig.launchctl.calls == []


def test_no_probe_stands_down(rig: SwitchRig) -> None:
    result = run_switch(rig, probe=None)
    assert (result.outcome, result.reason) == ("noop", "no_probe")
    assert rig.link_version() == OLD


@pytest.mark.parametrize("bad", ["", "../x", "0.41.3-rc", "0.41.3/../..", "latest"])
def test_unsafe_pin_is_noop(rig: SwitchRig, bad: str) -> None:
    rig.pin = bad
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "pin_unreadable")
    assert rig.link_version() == OLD


def test_pin_reader_error_is_noop(rig: SwitchRig) -> None:
    def boom() -> str:
        raise ValueError("no")

    rig.pin_reader = boom  # type: ignore[method-assign]
    assert run_switch(rig).reason == "pin_unreadable"


def prune_rig(tmp_path: Path) -> SwitchRig:
    rig = SwitchRig(tmp_path, installed=("0.41.0", OLD, PREV, NEW, NEWER))
    rig.link.unlink()
    rig.link.symlink_to(rig.root / f"ollama-{PREV}")
    rig.ollama._version = PREV
    (rig.root / "ollama-staging-0.41.9").mkdir()
    return rig


def test_prune_keeps_exactly_target_previous_and_candidate_and_only_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    failing = prune_rig(tmp_path / "a")
    failing.health_for[NEW] = False
    before = failing.versions_on_disk()
    assert run_switch(failing).outcome == "rolled_back"
    assert failing.versions_on_disk() == before
    assert failing.link_version() == PREV

    ok = prune_rig(tmp_path / "b")
    assert run_switch(ok).outcome == "switched"
    assert ok.link_version() == NEW
    assert ok.versions_on_disk() == sorted([PREV, NEW, NEWER, "staging-0.41.9"])
    assert (ok.root / f"ollama-{PREV}" / "bin" / "ollama").exists()


def test_prune_drops_older_than_previous_and_keeps_target_and_previous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    rig = SwitchRig(tmp_path, installed=(OLD, NEW, "0.41.0"))
    rig.pin = NEW
    assert run_switch(rig).outcome == "switched"
    assert rig.versions_on_disk() == [OLD, NEW]


def test_read_pin_from_origin_uses_git_show(tmp_path: Path) -> None:
    seen: list[tuple[list[str], Path | None]] = []

    def run(argv, cwd=None, env=None, input=None):  # type: ignore[no-untyped-def]
        seen.append((list(argv), cwd))
        return RunResult(0, json.dumps({"pinned_engine": PINNED_ENGINE, "rows": []}))

    assert switcher.read_pin_from_origin(run, tmp_path) == PINNED_ENGINE
    argv, cwd = seen[0]
    assert argv[:2] == ["git", "show"] and argv[2].startswith("origin/main:")
    assert argv[2].endswith("comparison.json") and cwd == tmp_path


@pytest.mark.parametrize(
    "result",
    [
        RunResult(1, "fatal"),
        RunResult(0, "not json"),
        RunResult(0, json.dumps({"pinned_engine": "../x"})),
        RunResult(0, json.dumps({})),
    ],
)
def test_read_pin_from_origin_rejects_bad_output(tmp_path: Path, result: RunResult) -> None:
    with pytest.raises(ValueError):
        switcher.read_pin_from_origin(lambda *a, **k: result, tmp_path)


def test_manual_rollback_repoints_and_pauses(rig: SwitchRig) -> None:
    assert run_switch(rig).outcome == "switched"
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert rig.link_version() == OLD
    assert paused_text(rig) == "manual"
    assert rig.store.load().extra["previous_engine"] == NEW
    assert not (rig.dir / "switch.lock").exists()


def test_manual_rollback_without_previous_is_noop(rig: SwitchRig) -> None:
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.reason) == ("noop", "no_previous")
    assert rig.link_version() == OLD


def test_manual_rollback_refuses_while_weekly_lock_live(rig: SwitchRig) -> None:
    assert run_switch(rig).outcome == "switched"
    write_run_lock(rig)
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.reason) == ("noop", "weekly_lock")
    assert rig.link_version() == NEW


def test_manual_rollback_verify_failure_pauses_rollback_failed(rig: SwitchRig) -> None:
    assert run_switch(rig).outcome == "switched"
    rig.reports[OLD] = "0.0.1"
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert result.outcome == "failed"
    assert paused_text(rig) == "rollback_failed"
    assert rig.notes.reasons == ["rollback_failed"]


def test_failed_switch_does_not_resolve_the_issue(rig: SwitchRig) -> None:
    rig.health_for[NEW] = False
    run_switch(rig)
    assert rig.resolved == []


def test_manual_rollback_without_probe_is_noop_no_probe(rig: SwitchRig) -> None:
    assert run_switch(rig).outcome == "switched"
    result = switcher.rollback(env=rig.env(), cfg=make_cfg())
    assert (result.outcome, result.reason) == ("noop", "no_probe")
    assert rig.link_version() == NEW


def test_directory_at_swap_temp_name_self_heals(rig: SwitchRig) -> None:
    tmp = rig.root / ".ollama.switch-tmp"
    (tmp / "junk").mkdir(parents=True)
    assert run_switch(rig).outcome == "switched"
    assert rig.link_version() == NEW and not tmp.exists()


def test_unremovable_swap_temp_is_a_typed_failure(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp = rig.root / ".ollama.switch-tmp"
    tmp.mkdir()
    monkeypatch.setattr(
        switcher.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(OSError("busy"))
    )
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("failed", "swap_error")
    assert rig.link_version() == OLD
    assert paused_text(rig) == "switch_failed"


def seed_crashed_switch(
    rig: SwitchRig,
    *,
    link_on: str,
    previous: str | None = OLD,
    op: str | None = "switch",
    frm: str = OLD,
    to: str = NEW,
) -> None:
    """A dead owner's switch.lock in phase switching, with the in-flight record `op` (or none)."""
    deadline = rig.clock.now() + timedelta(hours=1)
    (rig.dir / "switch.lock").write_text(
        json.dumps(
            {"pid": 7, "start_time": "t7", "phase": "switching", "deadline": deadline.isoformat()}
        )
    )
    state = rig.store.load()
    if previous is not None:
        state.extra["previous_engine"] = previous
    if op is not None:
        state.extra["switch_op"] = {"op": op, "from": frm, "to": to}
    rig.store.save(state)
    rig.link.unlink()
    rig.link.symlink_to(rig.root / f"ollama-{link_on}")


def new_process(rig: SwitchRig) -> None:
    """The first process is gone: later locks it left behind are stale."""
    rig.proc.own = 101
    rig.proc.table = {101: "t101"}


def fresh_process(rig: SwitchRig, pid: int) -> None:
    """Run as a distinct process, so the lock a previous run left behind reads as stale."""
    rig.proc.own = pid
    rig.proc.table = {pid: f"t{pid}"}


def seed_finishing_lock(rig: SwitchRig, *, link_on: str, previous: str = OLD) -> None:
    """A dead owner's switch.lock in phase finishing, with `previous_engine` and the link set."""
    deadline = rig.clock.now() + timedelta(hours=1)
    (rig.dir / "switch.lock").write_text(
        json.dumps(
            {"pid": 7, "start_time": "t7", "phase": "finishing", "deadline": deadline.isoformat()}
        )
    )
    state = rig.store.load()
    state.extra["previous_engine"] = previous
    rig.store.save(state)
    rig.link.unlink()
    rig.link.symlink_to(rig.root / f"ollama-{link_on}")
    rig.ollama._version = link_on


def test_crash_after_temp_link_created_cleans_up_and_confirms(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=OLD)
    (rig.root / ".ollama.switch-tmp").symlink_to(rig.root / f"ollama-{NEW}")
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "crashed_switch_confirmed")
    assert rig.link_version() == OLD
    assert not (rig.root / ".ollama.switch-tmp").is_symlink()
    assert not (rig.dir / "switch.lock").exists()
    assert paused_text(rig) is None


def test_crash_after_swap_with_healthy_new_engine_is_confirmed(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.ollama._version = OLD  # the agent was never restarted
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "crashed_switch_confirmed")
    assert rig.link_version() == NEW
    assert rig.ollama.version() == NEW
    assert [c for c in rig.launchctl.calls if c[0] == "kickstart"] == [
        ("kickstart", OLLAMA),
        ("kickstart", ORCH),
    ]
    assert paused_text(rig) is None
    assert not (rig.dir / "switch.lock").exists()


def test_crash_after_swap_with_failing_engine_rolls_back(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False
    result = run_switch(rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert rig.link_version() == OLD
    assert paused_text(rig) == "switch_failed"
    assert rig.notes.reasons == ["switch_failed"]
    assert not (rig.dir / "switch.lock").exists()


def test_crash_mid_restart_orchestrator_down_is_waited_out_and_confirmed(
    rig: SwitchRig,
) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False

    def orchestrator_comes_up(op: str, label: str) -> None:
        if op == "kickstart" and label == ORCH:
            rig.health_for[NEW] = True

    rig.hook_extra = orchestrator_comes_up
    result = run_switch(rig)
    assert result.reason == "crashed_switch_confirmed"
    assert rig.link_version() == NEW


def test_crashed_switch_on_previous_with_dead_engine_pauses_rollback_failed(
    rig: SwitchRig,
) -> None:
    seed_crashed_switch(rig, link_on=OLD)
    rig.reports[OLD] = "0.0.1"
    rig.ollama._version = "0.0.1"
    result = run_switch(rig)
    assert result.outcome == "failed"
    assert paused_text(rig) == "rollback_failed"
    assert rig.notes.reasons == ["rollback_failed"]


def test_manual_rollback_heals_a_crashed_switch_first(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert rig.link_version() == OLD
    assert paused_text(rig) == "switch_failed"


def test_live_switch_lock_is_not_treated_as_crashed(rig: SwitchRig) -> None:
    rig.proc.table[7] = "t7"
    seed_crashed_switch(rig, link_on=NEW)
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "switch_lock")
    assert rig.launchctl.calls == []


def lock_after_weekly_race(rig: SwitchRig, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([False, True])
    monkeypatch.setattr(switcher, "_weekly_lock_live", lambda env: next(answers, False))


def test_weekly_lock_recheck_exit_keeps_the_crash_for_the_next_run(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False
    lock_after_weekly_race(rig, monkeypatch)
    first = run_switch(rig)
    assert (first.outcome, first.reason) == ("noop", "weekly_lock")
    assert (rig.dir / "switch.lock").exists()
    new_process(rig)
    second = run_switch(rig)
    assert (second.outcome, second.version) == ("rolled_back", OLD)
    assert rig.link_version() == OLD


def test_exception_loading_state_during_heal_keeps_lock_and_next_run_heals(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False
    real = switcher._load_op
    calls: list[int] = []

    def flaky(env):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk")
        return real(env)

    monkeypatch.setattr(switcher, "_load_op", flaky)
    first = run_switch(rig)
    assert (first.outcome, first.reason) == ("failed", "settle_error")
    assert paused_text(rig) == "rollback_failed"
    assert (rig.dir / "switch.lock").exists()
    new_process(rig)
    clear_paused(rig.dir)
    second = run_switch(rig)
    assert (second.outcome, second.version) == ("rolled_back", OLD)


def test_a_finishing_lock_stands_down_when_the_current_engine_is_healthy(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False
    real = switcher.set_paused
    monkeypatch.setattr(
        switcher, "set_paused", lambda *a, **k: (_ for _ in ()).throw(OSError("ro"))
    )
    first = run_switch(rig)
    assert (first.outcome, first.reason) == ("failed", "settle_error_unpaused")
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "finishing"
    assert rig.link_version() == OLD  # the rollback itself had already happened
    # The pause becomes writable and the engine on OLD is healthy, so a later run re-verifies the
    # link as it stands, stands down and releases the lock. It never starts a fresh switch.
    monkeypatch.setattr(switcher, "set_paused", real)
    new_process(rig)
    kicks = len([c for c in rig.launchctl.calls if c[0] == "kickstart"])
    second = run_switch(rig)
    assert (second.outcome, second.reason) == ("noop", "finishing_confirmed")
    assert rig.link_version() == OLD
    assert paused_text(rig) is None
    assert op_record(rig) is None
    assert not (rig.dir / "switch.lock").exists()
    assert len([c for c in rig.launchctl.calls if c[0] == "kickstart"]) == kicks


def test_crash_without_in_flight_record_never_rolls_back_on_stale_previous(
    rig: SwitchRig,
) -> None:
    seed_crashed_switch(rig, link_on=NEW, previous=OLD, op=None)
    rig.health_for[NEW] = False
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("failed", "rollback_failed")
    assert rig.link_version() == NEW
    assert paused_text(rig) == "rollback_failed"
    assert len([c for c in rig.launchctl.calls if c[0] == "kickstart"]) == 2  # one restart


def test_crash_without_record_and_healthy_engine_is_not_restarted(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=OLD, previous=None, op=None)
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "crashed_switch_confirmed")
    assert rig.launchctl.calls == []


def test_previous_directory_pruned_while_link_on_new_fails_safe(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    shutil.rmtree(rig.root / f"ollama-{OLD}")
    rig.health_for[NEW] = False
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("failed", "rollback_failed")
    assert rig.link_version() == NEW
    assert paused_text(rig) == "rollback_failed"


def test_crash_during_automatic_rollback_settles_as_paused(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=OLD, op="rolling_back")
    result = run_switch(rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert paused_text(rig) == "switch_failed"
    assert rig.notes.reasons == ["switch_failed"]


def test_crash_during_manual_rollback_settles_as_manual_pause(rig: SwitchRig) -> None:
    seed_crashed_switch(rig, link_on=OLD, op="rollback", frm=NEW, to=OLD)
    result = run_switch(rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert paused_text(rig) == "manual"
    assert rig.notes.reasons == []


@pytest.mark.parametrize("how", ["paused", "disabled"])
def test_paused_or_disabled_run_leaves_a_crashed_lock_for_a_later_run(
    rig: SwitchRig, how: str
) -> None:
    seed_crashed_switch(rig, link_on=NEW)
    rig.health_for[NEW] = False
    before = (rig.dir / "switch.lock").read_text()
    if how == "paused":
        set_paused(rig.dir, "manual")
    result = run_switch(rig, enabled=how != "disabled")
    assert result.outcome == "noop"
    assert (rig.dir / "switch.lock").read_text() == before
    assert rig.launchctl.calls == []
    clear_paused(rig.dir)
    assert run_switch(rig).outcome == "rolled_back"


def test_a_hung_step_does_not_make_a_live_switch_lock_stale(rig: SwitchRig) -> None:
    seen: list[bool] = []

    def slow_launchctl(op: str, label: str) -> None:
        if op == "kickstart" and not seen:
            rig.clock.advance(minutes=90)
            info = lock.read(rig.dir / "switch.lock")
            seen.append(lock.is_stale(info, now=rig.clock.now(), proc=rig.proc))

    rig.hook_extra = slow_launchctl
    assert run_switch(rig).outcome == "switched"
    assert seen == [False]


def op_record(rig: SwitchRig) -> object:
    return rig.store.load().extra.get("switch_op")


def test_switch_op_is_cleared_after_success(rig: SwitchRig) -> None:
    assert run_switch(rig).outcome == "switched"
    assert op_record(rig) is None


def test_switch_op_is_cleared_after_a_rollback(rig: SwitchRig) -> None:
    rig.health_for[NEW] = False
    assert run_switch(rig).outcome == "rolled_back"
    assert op_record(rig) is None


def test_switch_op_is_cleared_after_a_swap_error(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        switcher, "_point_link", lambda *a, **k: (_ for _ in ()).throw(OSError("denied"))
    )
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("failed", "swap_error")
    assert op_record(rig) is None


def test_set_paused_raising_in_a_live_rollback_keeps_evidence_for_the_next_run(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.health_for[NEW] = False  # the switch verify fails, so a rollback to OLD runs
    real = switcher.set_paused
    monkeypatch.setattr(
        switcher, "set_paused", lambda *a, **k: (_ for _ in ()).throw(OSError("ro"))
    )
    with pytest.raises(OSError):
        run_switch(rig)
    # The pause could not be written, so the record and the lock are kept as crash evidence
    # instead of cleared and released: nothing would heal the engine otherwise.
    assert op_record(rig) is not None
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "switching"
    assert rig.link_version() == OLD
    # A later run reads the switching lock as a crash and settles it.
    monkeypatch.setattr(switcher, "set_paused", real)
    new_process(rig)
    second = run_switch(rig)
    assert second.outcome == "rolled_back"
    assert paused_text(rig) == "switch_failed"
    assert rig.link_version() == OLD
    assert op_record(rig) is None
    assert not (rig.dir / "switch.lock").exists()


def test_unexpected_exception_when_the_rollback_did_not_verify_keeps_evidence(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.health_for[NEW] = False
    rig.reports[OLD] = "0.0.1"  # the rollback to OLD will not verify either
    real = switcher.set_paused
    monkeypatch.setattr(
        switcher, "set_paused", lambda *a, **k: (_ for _ in ()).throw(OSError("ro"))
    )
    with pytest.raises(OSError):
        run_switch(rig)
    assert op_record(rig) is not None
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "switching"
    # A later run heals the crash and, the engine still unhealthy, settles it as a failed rollback.
    monkeypatch.setattr(switcher, "set_paused", real)
    new_process(rig)
    second = run_switch(rig)
    assert (second.outcome, second.reason) == ("failed", "rollback_failed")
    assert paused_text(rig) == "rollback_failed"
    assert not (rig.dir / "switch.lock").exists()


def put_stale_record(rig: SwitchRig) -> None:
    state = rig.store.load()
    state.extra["switch_op"] = {"op": "rolling_back", "from": OLD, "to": NEW}
    rig.store.save(state)


def test_a_stale_record_is_cleared_by_the_next_uncrashed_run(rig: SwitchRig) -> None:
    put_stale_record(rig)
    rig.pin = OLD  # up to date: the run decides nothing and changes nothing
    assert run_switch(rig).reason == "up_to_date"
    assert op_record(rig) is None


def test_a_stale_record_is_cleared_by_the_next_manual_rollback(rig: SwitchRig) -> None:
    put_stale_record(rig)
    assert switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig).reason == "no_previous"
    assert op_record(rig) is None


@pytest.mark.parametrize(
    "bad",
    [
        "text",
        ["switch"],
        {"op": "explode", "from": OLD, "to": NEW},
        {"op": "switch", "from": 5, "to": NEW},
        {"op": "switch", "from": "../x", "to": NEW},
        {"op": "switch", "from": OLD},
    ],
)
def test_a_malformed_record_verifies_without_rolling_back_and_is_cleared(
    rig: SwitchRig, bad: object
) -> None:
    seed_crashed_switch(rig, link_on=NEW, op=None)
    state = rig.store.load()
    state.extra["switch_op"] = bad
    rig.store.save(state)
    rig.health_for[NEW] = False
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("failed", "rollback_failed")
    assert rig.link_version() == NEW
    assert op_record(rig) is None


def test_manual_rollback_state_save_failure_still_pauses_and_reports(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_switch(rig).outcome == "switched"
    real = rig.store.save
    calls: list[int] = []

    def flaky(state: State) -> None:
        calls.append(1)
        if len(calls) == 2:  # the record write succeeds, the final save fails
            raise OSError("disk full")
        real(state)

    monkeypatch.setattr(rig.store, "save", flaky)
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.reason) == ("failed", "state_error")
    assert rig.link_version() == OLD
    assert paused_text(rig) == "manual"
    assert not (rig.dir / "switch.lock").exists()


def test_a_finishing_lock_keeps_watching_an_unhealthy_engine_until_it_is_paused(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No record: the crashed settlement left the link on the unhealthy NEW engine and could not
    # write the pause, so the lock is kept as `finishing` with the engine unmonitored.
    seed_crashed_switch(rig, link_on=NEW, op=None)
    rig.pin = NEW
    rig.health_for[NEW] = False
    real = switcher.set_paused
    monkeypatch.setattr(
        switcher, "set_paused", lambda *a, **k: (_ for _ in ()).throw(OSError("ro"))
    )
    first = run_switch(rig)
    assert first.reason == "settle_error_unpaused"
    assert paused_text(rig) is None
    assert rig.notes.reasons == ["rollback_failed"]  # notified once
    kicks = len([c for c in rig.launchctl.calls if c[0] == "kickstart"])
    assert kicks == 2  # one restart during the heal
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "finishing"

    # A later run cannot write the pause either: it re-verifies cheaply (no restart), keeps the
    # lock as finishing and does NOT forget the engine by returning up_to_date. It does not
    # notify again while the pause stays unwritable.
    fresh_process(rig, 101)
    again = run_switch(rig)
    assert (again.outcome, again.reason) == ("failed", "settle_error_unpaused")
    assert rig.notes.reasons == ["rollback_failed"]  # still one: the notice is deduped
    assert len([c for c in rig.launchctl.calls if c[0] == "kickstart"]) == kicks
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "finishing"

    # The pause becomes writable: the unhealthy engine is paused and the operator is notified.
    monkeypatch.setattr(switcher, "set_paused", real)
    fresh_process(rig, 102)
    paused_run = run_switch(rig)
    assert (paused_run.outcome, paused_run.reason) == ("failed", "settle_error")
    assert paused_text(rig) == "rollback_failed"
    assert rig.notes.reasons == ["rollback_failed", "rollback_failed"]
    assert len([c for c in rig.launchctl.calls if c[0] == "kickstart"]) == kicks
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "finishing"

    # The engine recovers and the operator clears the pause: the next run stands down cleanly.
    rig.health_for[NEW] = True
    clear_paused(rig.dir)
    fresh_process(rig, 103)
    done = run_switch(rig)
    assert (done.outcome, done.reason) == ("noop", "finishing_confirmed")
    assert not (rig.dir / "switch.lock").exists()


def test_manual_rollback_pause_write_failure_reports_and_does_not_propagate(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_switch(rig).outcome == "switched"  # link on NEW, previous OLD
    real = switcher.set_paused

    def flaky(state_dir: Path, reason: str) -> None:
        if reason == "manual":
            raise OSError("ro")
        real(state_dir, reason)

    monkeypatch.setattr(switcher, "set_paused", flaky)
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.reason) == ("failed", "state_error")
    assert rig.link_version() == OLD  # the link moved and verified
    assert paused_text(rig) is None  # the manual pause could not be written
    assert rig.notes.reasons == ["rollback_failed"]  # the operator was notified
    assert op_record(rig) is None
    assert not (rig.dir / "switch.lock").exists()


def test_rollback_runs_even_with_a_finishing_lock_on_an_unhealthy_engine(rig: SwitchRig) -> None:
    # A finishing lock on an unhealthy engine is exactly when the operator needs rollback. One
    # call must move the link to the previous version rather than returning a settle result.
    seed_finishing_lock(rig, link_on=NEW, previous=OLD)
    rig.health_for[NEW] = False
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert rig.link_version() == OLD
    assert paused_text(rig) == "manual"
    assert rig.store.load().extra["previous_engine"] == NEW
    assert op_record(rig) is None
    assert not (rig.dir / "switch.lock").exists()


def test_rollback_runs_once_with_a_finishing_lock_on_a_healthy_engine(rig: SwitchRig) -> None:
    # Even when the engine on the link is healthy, one rollback call performs the move; the
    # operator never has to run it twice.
    seed_finishing_lock(rig, link_on=NEW, previous=OLD)
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert rig.link_version() == OLD
    assert paused_text(rig) == "manual"
    assert not (rig.dir / "switch.lock").exists()


def test_an_exception_before_the_link_moves_releases_the_lock(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An unexpected error during the trigger checks (before any link change and before the record
    # is written) must release the lock, so the next run does not heal a crash that never was.
    monkeypatch.setattr(
        switcher, "_version_dir", lambda *a, **k: (_ for _ in ()).throw(OSError("probe down"))
    )
    with pytest.raises(OSError):
        run_switch(rig)
    assert op_record(rig) is None
    assert not (rig.dir / "switch.lock").exists()


def test_a_transient_verify_failure_in_a_finishing_lock_does_not_pause(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The engine is mid-reload: the first cheap check fails, the retry after a short wait passes,
    # so the finishing lock stands down instead of pausing a healthy engine.
    seed_finishing_lock(rig, link_on=NEW, previous=OLD)
    rig.pin = NEW
    calls = {"n": 0}

    def flaky_health(model: str) -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(rig, "health_loaded", flaky_health)
    result = run_switch(rig)
    assert (result.outcome, result.reason) == ("noop", "finishing_confirmed")
    assert paused_text(rig) is None
    assert calls["n"] >= 2  # the first check failed, the retry ran
    assert not (rig.dir / "switch.lock").exists()


def test_rollback_noop_on_a_finishing_lock_still_verifies_the_engine(
    rig: SwitchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The heal rolled back to the old engine (previous_engine == current) and could not write the
    # pause, so the lock is finishing and the engine unhealthy and unpaused. A manual rollback
    # finds nothing to move, but it must not drop the lock without verifying: it settles the
    # finishing lock, so the engine is kept under watch (lock kept, pause attempted).
    seed_finishing_lock(rig, link_on=OLD, previous=OLD)
    rig.health_for[OLD] = False
    monkeypatch.setattr(
        switcher, "set_paused", lambda *a, **k: (_ for _ in ()).throw(OSError("ro"))
    )
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.reason) == ("failed", "settle_error_unpaused")
    assert rig.link_version() == OLD
    assert paused_text(rig) is None
    assert rig.notes.reasons == ["rollback_failed"]
    info = lock.read(rig.dir / "switch.lock")
    assert info is not None and info.phase == "finishing"


def test_rollback_of_a_finishing_lock_clears_the_settle_notified_marker(rig: SwitchRig) -> None:
    seed_finishing_lock(rig, link_on=NEW, previous=OLD)
    state = rig.store.load()
    state.extra["settle_notified"] = True
    rig.store.save(state)
    result = switcher.rollback(env=rig.env(), cfg=make_cfg(), probe=rig)
    assert (result.outcome, result.version) == ("rolled_back", OLD)
    assert rig.store.load().extra.get("settle_notified") is None
    assert not (rig.dir / "switch.lock").exists()
