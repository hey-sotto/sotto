# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Lock file tests (#53). A fake `ProcInfo` supplies process facts; no real process is signalled."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import threading
import unittest.mock as mock
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.runner import RunResult

NOW = datetime(2026, 12, 7, 0, 30, tzinfo=UTC)
DEADLINE = NOW + timedelta(hours=6, minutes=30)
_D = "2026-12-07T07:00:00+00:00"


class FakeProc:
    """A fake process table: pid to start time."""

    def __init__(self, own: int = 100, table: dict[int, str] | None = None) -> None:
        self.own = own
        self.table = {own: "Sun Dec  6 23:00:00 2026"} if table is None else table

    def pid_alive(self, pid: int) -> bool:
        return pid in self.table

    def start_time(self, pid: int) -> str | None:
        return self.table.get(pid)

    def own_pid(self) -> int:
        return self.own


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "run.lock"


def _raw(path: Path, **over: object) -> None:
    data = {"pid": 7, "start_time": "t7", "phase": "window", "deadline": DEADLINE.isoformat()}
    data.update(over)
    path.write_text(json.dumps(data))


def test_exclusive_create_blocks_second_start(path: Path) -> None:
    proc = FakeProc()
    first = lock.acquire(path, phase="discovering", deadline=DEADLINE, proc=proc)
    with pytest.raises(lock.LockHeld):
        lock.acquire(path, phase="discovering", deadline=DEADLINE, proc=FakeProc(own=200))
    info = lock.read(path)
    assert info is not None and info.pid == 100
    first.release()
    assert not path.exists()


def test_lock_file_contents_and_mode(path: Path) -> None:
    lock.acquire(path, phase="installing", deadline=DEADLINE, proc=FakeProc())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = json.loads(path.read_text())
    assert set(data) == {"pid", "start_time", "phase", "deadline"}
    assert data["pid"] == 100 and data["phase"] == "installing"


def test_acquire_rejects_unknown_phase(path: Path) -> None:
    with pytest.raises(ValueError, match="phase"):
        lock.acquire(path, phase="bogus", deadline=DEADLINE, proc=FakeProc())
    assert not path.exists()


def test_acquire_rejects_naive_deadline(path: Path) -> None:
    with pytest.raises(ValueError, match="timezone"):
        lock.acquire(path, phase="window", deadline=datetime(2026, 12, 7, 7), proc=FakeProc())


def test_read_missing_is_none(path: Path) -> None:
    assert lock.read(path) is None


def test_stale_dead_pid(path: Path) -> None:
    _raw(path)
    info = lock.read(path)
    assert info is not None
    assert lock.is_stale(info, now=NOW, proc=FakeProc(table={}))


def test_stale_reused_pid(path: Path) -> None:
    _raw(path)
    info = lock.read(path)
    assert info is not None
    proc = FakeProc(table={7: "a different start"})
    assert lock.is_stale(info, now=NOW, proc=proc)


def test_stale_past_deadline(path: Path) -> None:
    _raw(path)
    info = lock.read(path)
    assert info is not None
    proc = FakeProc(table={7: "t7"})
    assert lock.is_stale(info, now=DEADLINE + timedelta(seconds=1), proc=proc)


def test_live_lock_is_never_stale(path: Path) -> None:
    _raw(path)
    info = lock.read(path)
    assert info is not None
    proc = FakeProc(table={7: "t7"})
    assert not lock.is_stale(info, now=NOW, proc=proc)
    assert not lock.is_stale(info, now=DEADLINE, proc=proc)


def test_unreadable_start_time_of_live_pid_is_not_stale(path: Path) -> None:
    class NoStart(FakeProc):
        def start_time(self, pid: int) -> str | None:
            return None

    _raw(path)
    info = lock.read(path)
    assert info is not None
    assert not lock.is_stale(info, now=NOW, proc=NoStart(table={7: "x"}))


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        '{"pid": 7}',
        '{"pid": "7", "start_time": "t", "phase": "window", "deadline": "' + _D + '"}',
        '{"pid": 7, "start_time": "t", "phase": "bogus", "deadline": "' + _D + '"}',
        '{"pid": 7, "start_time": "t", "phase": "window", "deadline": "not a time"}',
        '{"pid": 7, "start_time": "t", "phase": "window", "deadline": "2026-12-07T07:00:00"}',
    ],
)
def test_corrupt_lock_is_held_until_the_generous_bound(path: Path, content: str) -> None:
    path.write_text(content)
    mtime = NOW.timestamp()
    os.utime(path, (mtime, mtime))
    info = lock.read(path)
    assert info is not None and info.corrupt
    proc = FakeProc(table={})
    assert not lock.is_stale(info, now=NOW + timedelta(hours=1), proc=proc)
    assert not lock.is_stale(info, now=NOW + lock.CORRUPT_STALE_AFTER, proc=proc)
    assert lock.is_stale(info, now=NOW + lock.CORRUPT_STALE_AFTER + timedelta(seconds=1), proc=proc)


def test_acquire_over_corrupt_lock_is_blocked(path: Path) -> None:
    path.write_text("")
    with pytest.raises(lock.LockHeld):
        lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())


def test_phase_rewrite_is_atomic(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handle = lock.acquire(path, phase="discovering", deadline=DEADLINE, proc=FakeProc())
    calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        # At the moment of the swap, the live file must still hold the old, complete content.
        assert json.loads(path.read_text())["phase"] == "discovering"
        assert json.loads(Path(src).read_text())["phase"] == "installing"
        calls.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(lock.os, "replace", spy)
    handle.set_phase("installing")
    assert len(calls) == 1 and calls[0][1] == str(path)
    info = lock.read(path)
    assert info is not None and info.phase == "installing" and info.pid == 100
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in path.parent.iterdir()) == [".run.lock.guard", "run.lock"]


def test_set_phase_rejects_unknown_phase(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    with pytest.raises(ValueError, match="phase"):
        handle.set_phase("bogus")
    info = lock.read(path)
    assert info is not None and info.phase == "window"


def test_set_phase_refuses_when_not_owner(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    _raw(path, pid=7)
    with pytest.raises(lock.LockLost):
        handle.set_phase("restoring")
    info = lock.read(path)
    assert info is not None and info.pid == 7 and info.phase == "window"


def test_set_phase_refuses_when_lock_removed(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    path.unlink()
    with pytest.raises(lock.LockLost):
        handle.set_phase("restoring")
    assert not path.exists()


def test_release_leaves_another_owners_lock(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    _raw(path, pid=7)
    handle.release()
    assert path.exists()
    assert lock.read(path).pid == 7  # type: ignore[union-attr]


def test_release_leaves_same_pid_with_other_start_time(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    _raw(path, pid=100, start_time="someone else")
    handle.release()
    assert path.exists()


def test_release_is_idempotent_and_leaves_corrupt_file(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    handle.release()
    handle.release()
    path.write_text("junk")
    handle.release()
    assert path.read_text() == "junk"


def test_takeover_of_stale_lock_by_release_then_acquire(path: Path) -> None:
    _raw(path)
    info = lock.read(path)
    assert info is not None
    assert lock.is_stale(info, now=NOW, proc=FakeProc(table={}))
    path.unlink()
    handle = lock.acquire(path, phase="restoring", deadline=DEADLINE, proc=FakeProc())
    assert lock.read(path).phase == "restoring"  # type: ignore[union-attr]
    handle.release()


class FakeRunner:
    def __init__(self, result: RunResult) -> None:
        self.result = result
        self.calls: list[list[str]] = []
        self.envs: list[object] = []

    def __call__(self, argv, cwd=None, env=None) -> RunResult:  # type: ignore[no-untyped-def]
        self.calls.append(list(argv))
        self.envs.append(env)
        return self.result


def test_os_proc_info_start_time_uses_ps() -> None:
    runner = FakeRunner(RunResult(0, "Sun Dec  6 23:00:00 2026\n"))
    proc = lock.OsProcInfo(runner)
    # Parsed as UTC and stored as epoch seconds, so spacing and locale cannot change it.
    assert proc.start_time(4321) == str(int(datetime(2026, 12, 6, 23, tzinfo=UTC).timestamp()))
    assert runner.calls == [["ps", "-o", "lstart=", "-p", "4321"]]


def test_os_proc_info_pins_locale_and_timezone() -> None:
    runner = FakeRunner(RunResult(0, "Sun Dec  6 23:00:00 2026\n"))
    lock.OsProcInfo(runner).start_time(1)
    assert runner.envs[0] is not None
    assert runner.envs[0]["LC_ALL"] == "C" and runner.envs[0]["TZ"] == "UTC"


def test_os_proc_info_unparseable_start_time_is_whitespace_normalized() -> None:
    proc = lock.OsProcInfo(FakeRunner(RunResult(0, "  odd   text \n")))
    assert proc.start_time(1) == "odd text"


@pytest.mark.parametrize("result", [RunResult(1, ""), RunResult(0, "  \n"), RunResult(127, "x")])
def test_os_proc_info_start_time_missing(result: RunResult) -> None:
    assert lock.OsProcInfo(FakeRunner(result)).start_time(4321) is None


def test_os_proc_info_pid_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        if pid == 2:
            raise ProcessLookupError
        if pid == 3:
            raise PermissionError

    monkeypatch.setattr(lock.os, "kill", fake_kill)
    proc = lock.OsProcInfo(FakeRunner(RunResult(0, "")))
    assert proc.pid_alive(1)
    assert not proc.pid_alive(2)
    assert proc.pid_alive(3)  # exists, owned by someone else
    assert not proc.pid_alive(0)
    assert not proc.pid_alive(-5)
    assert sent == [(1, 0), (2, 0), (3, 0)]  # signal 0 only, and never for pid <= 0


def test_os_proc_info_own_pid() -> None:
    assert lock.OsProcInfo(FakeRunner(RunResult(0, ""))).own_pid() == os.getpid()


class NoStartProc(FakeProc):
    """A process table where `ps` cannot report a start time."""

    def start_time(self, pid: int) -> str | None:
        return None


def test_unknown_start_time_is_recorded_as_null_not_empty(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=NoStartProc())
    assert json.loads(path.read_text())["start_time"] is None
    info = lock.read(path)
    assert info is not None and not info.corrupt and info.start_time is None
    handle.release()
    assert not path.exists()


def test_unknown_recorded_start_time_never_means_reused_pid(path: Path) -> None:
    lock.acquire(path, phase="window", deadline=DEADLINE, proc=NoStartProc(own=7, table={7: "x"}))
    info = lock.read(path)
    assert info is not None
    # ps works later and reports a real string: still not a mismatch.
    assert not lock.is_stale(info, now=NOW, proc=FakeProc(table={7: "t7"}))


@pytest.mark.parametrize("phase", sorted(lock.PHASES))
def test_every_phase_round_trips(path: Path, phase: str) -> None:
    handle = lock.acquire(path, phase=phase, deadline=DEADLINE, proc=FakeProc())
    info = lock.read(path)
    assert info is not None and info.phase == phase
    handle.release()


def test_switch_lock_uses_switching_phase(path: Path) -> None:
    handle = lock.acquire(path, phase="switching", deadline=DEADLINE, proc=FakeProc())
    handle.set_phase("switching")
    info = lock.read(path)
    assert info is not None and info.phase == "switching"


def test_take_over_stale_removes_a_stale_lock(path: Path) -> None:
    _raw(path)
    assert lock.take_over_stale(path, now=NOW, proc=FakeProc(table={})) is True
    assert not path.exists()


def test_take_over_stale_leaves_a_live_lock(path: Path) -> None:
    _raw(path)
    assert lock.take_over_stale(path, now=NOW, proc=FakeProc(table={7: "t7"})) is False
    assert path.exists()


def test_take_over_stale_with_no_lock_is_false(path: Path) -> None:
    assert lock.take_over_stale(path, now=NOW, proc=FakeProc()) is False


def test_take_over_rechecks_staleness_under_the_guard(path: Path) -> None:
    """A holder that is replaced between the caller's look and the removal is not removed."""
    _raw(path)

    class Racy(FakeProc):
        calls = 0

        def pid_alive(self, pid: int) -> bool:
            self.calls += 1
            return self.calls > 1  # looks dead first, alive on a re-check

    proc = Racy(table={7: "t7"})
    seen = lock.read(path)
    assert seen is not None and lock.is_stale(seen, now=NOW, proc=proc)
    assert lock.take_over_stale(path, now=NOW, proc=proc) is False
    assert path.exists()


def test_past_deadline_owner_cannot_clobber_a_takeover(path: Path) -> None:
    proc = FakeProc()
    old = lock.acquire(path, phase="window", deadline=DEADLINE, proc=proc)
    late = DEADLINE + timedelta(minutes=1)
    assert lock.take_over_stale(path, now=late, proc=proc) is True
    new = lock.acquire(
        path, phase="restoring", deadline=late + timedelta(hours=1), proc=FakeProc(own=200)
    )
    with pytest.raises(lock.LockLost):
        old.set_phase("finishing")
    old.release()
    info = lock.read(path)
    assert info is not None and info.pid == 200 and info.phase == "restoring"
    new.release()


def test_set_phase_swaps_the_file_while_holding_the_guard(path: Path) -> None:
    """The guard is held (a second flock is refused) at the instant of the swap."""
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    order: list[str] = []
    real_replace = os.replace

    def spy(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        guard = os.open(path.parent / ".run.lock.guard", os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(guard)
        order.append("replace under guard")
        real_replace(src, dst)

    with mock.patch.object(lock.os, "replace", spy):
        handle.set_phase("restoring")
    assert order == ["replace under guard"]


def test_unreadable_lock_is_reported_not_silently_held(path: Path) -> None:
    path.write_text("{}")
    path.chmod(0)
    try:
        with pytest.raises(lock.LockUnreadable):
            lock.read(path)
        with pytest.raises(lock.LockUnreadable):
            lock.take_over_stale(path, now=NOW, proc=FakeProc())
    finally:
        path.chmod(0o600)
    assert path.exists()


def test_unreadable_lock_is_not_owned_by_a_handle(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    path.chmod(0)
    try:
        with pytest.raises(lock.LockLost):
            handle.set_phase("restoring")
        handle.release()
    finally:
        path.chmod(0o600)
    assert path.exists()


def test_corrupt_lock_take_over_follows_the_mtime_bound(path: Path) -> None:
    path.write_text("")
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    assert lock.take_over_stale(path, now=NOW + timedelta(hours=1), proc=FakeProc()) is False
    later = NOW + lock.CORRUPT_STALE_AFTER + timedelta(seconds=1)
    assert lock.take_over_stale(path, now=later, proc=FakeProc()) is True
    assert not path.exists()


def test_take_over_blocks_while_another_holds_the_guard(path: Path) -> None:
    _raw(path)
    result: list[bool] = []
    done = threading.Event()

    def takeover() -> None:
        result.append(lock.take_over_stale(path, now=NOW, proc=FakeProc(table={})))
        done.set()

    with lock._guard(path):
        worker = threading.Thread(target=takeover, daemon=True)
        worker.start()
        assert not done.wait(0.3)  # blocked on the guard
        assert path.exists()
    assert done.wait(5)
    worker.join(5)
    assert result == [True]
    assert not path.exists()


def test_release_is_a_no_op_when_the_directory_is_missing(tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    handle = lock.acquire(gone / "run.lock", phase="window", deadline=DEADLINE, proc=FakeProc())
    for child in gone.iterdir():
        child.unlink()
    gone.rmdir()
    handle.release()  # must not raise


def test_release_is_a_no_op_when_the_directory_is_unwritable(path: Path) -> None:
    handle = lock.acquire(path, phase="window", deadline=DEADLINE, proc=FakeProc())
    (path.parent / ".run.lock.guard").unlink(missing_ok=True)
    path.parent.chmod(0o500)
    try:
        handle.release()  # guard cannot be created: nothing removed, nothing raised
        assert path.exists()
    finally:
        path.parent.chmod(0o700)


def test_take_over_reports_a_guard_failure_as_lock_error(tmp_path: Path) -> None:
    with pytest.raises(lock.LockError):
        lock.take_over_stale(tmp_path / "gone" / "run.lock", now=NOW, proc=FakeProc())
    assert issubclass(lock.LockUnreadable, lock.LockError)
