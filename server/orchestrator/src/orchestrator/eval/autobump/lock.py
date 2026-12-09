# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Lock files for the weekly run and the engine switch (#53).

Two lock files share one format: `run.lock` (taken by `run` and by `recover`) and `switch.lock`
(taken by the switcher, phase `switching`). Each is one JSON object with the owner `pid`, the
owner's process `start_time` (so a reused pid is not mistaken for the owner), the `phase` and the
hard `deadline`.

This module only reads and writes lock files. It never kills a process and never deletes a lock
it does not own; clearing a stale lock is `recover`'s job, and it takes the lock over by removing
the stale file and calling `acquire`.

Staleness fails closed. A lock is stale only when its owner is provably gone (pid not alive, or
alive with a different start time) or it is past its recorded deadline. A lock file that cannot
be parsed (an empty or half-written file left by a crash between create and write) is held, not
stale, until it is older than `CORRUPT_STALE_AFTER`, because its owner might be alive and we
cannot tell. The bound is generous: longer than any run (the window is 6.5 hours).
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from orchestrator.eval.autobump.runner import Runner

PHASES = frozenset({"discovering", "installing", "window", "restoring", "finishing", "switching"})
CORRUPT_STALE_AFTER = timedelta(hours=24)
_MODE = 0o600


class LockHeld(Exception):
    """The lock file already exists, so another owner (or a crash) holds it."""


class LockLost(Exception):
    """This handle no longer owns the lock file (removed, replaced or unreadable)."""


class ProcInfo(Protocol):
    """Facts about processes, injected so tests never signal a real one."""

    def pid_alive(self, pid: int) -> bool:
        """Report whether a process with this pid exists."""
        ...

    def start_time(self, pid: int) -> str | None:
        """Return an opaque start-time string for the pid, or None when unknown."""
        ...

    def own_pid(self) -> int:
        """Return this process's pid."""
        ...


class OsProcInfo:
    """`ProcInfo` backed by `os.kill(pid, 0)` and `ps -o lstart=`.

    Arguments:
        runner: The command runner used to call `ps`.
    """

    def __init__(self, runner: Runner) -> None:
        self._runner = runner

    def pid_alive(self, pid: int) -> bool:
        """Report whether a process exists, using signal 0 (which sends nothing).

        Arguments:
            pid: The process id. Zero and negative values are never alive (they would address
                process groups).

        Returns:
            True if the process exists, including one owned by another user.
        """
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def start_time(self, pid: int) -> str | None:
        """Read the process start time from `ps`.

        Arguments:
            pid: The process id.

        Returns:
            The `lstart` text, or None when `ps` fails or prints nothing.
        """
        result = self._runner(["ps", "-o", "lstart=", "-p", str(pid)])
        text = result.output.strip()
        if result.returncode != 0 or not text:
            return None
        return text

    def own_pid(self) -> int:
        """Return this process's pid."""
        return os.getpid()


@dataclass(frozen=True)
class LockInfo:
    """The parsed contents of a lock file.

    Arguments:
        pid: The owner's pid (0 when the file is corrupt).
        start_time: The owner's start time as recorded (empty when corrupt).
        phase: The recorded phase (empty when corrupt).
        deadline: The recorded hard deadline, timezone-aware (None when corrupt).
        corrupt: True when the file exists but is not a valid lock.
        mtime: The file's modification time, used only to age a corrupt lock.
    """

    pid: int
    start_time: str
    phase: str
    deadline: datetime | None
    corrupt: bool = False
    mtime: datetime | None = None


def _check_phase(phase: str) -> None:
    if phase not in PHASES:
        raise ValueError(f"unknown lock phase {phase!r}; expected one of {sorted(PHASES)}")


def _check_deadline(deadline: datetime) -> None:
    if deadline.tzinfo is None:
        raise ValueError("lock deadline needs a timezone")


def _encode(pid: int, start_time: str, phase: str, deadline: datetime) -> bytes:
    body = {"pid": pid, "start_time": start_time, "phase": phase, "deadline": deadline.isoformat()}
    return (json.dumps(body) + "\n").encode()


def read(path: Path) -> LockInfo | None:
    """Read a lock file.

    Arguments:
        path: The lock file.

    Returns:
        None when there is no file. A `LockInfo` with `corrupt=True` when the file exists but
        is not a valid lock (so a caller treats it as held). Otherwise the parsed lock.
    """
    try:
        raw = path.read_bytes()
        mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except FileNotFoundError:
        return None
    except OSError:
        return LockInfo(0, "", "", None, corrupt=True, mtime=None)
    corrupt = LockInfo(0, "", "", None, corrupt=True, mtime=mtime)
    try:
        data = json.loads(raw)
        pid, start, phase = data["pid"], data["start_time"], data["phase"]
        deadline = datetime.fromisoformat(data["deadline"])
    except (ValueError, KeyError, TypeError):
        return corrupt
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or not isinstance(start, str)
        or phase not in PHASES
        or deadline.tzinfo is None
    ):
        return corrupt
    return LockInfo(pid, start, phase, deadline, mtime=mtime)


def is_stale(info: LockInfo, *, now: datetime, proc: ProcInfo) -> bool:
    """Decide whether a lock may be taken over.

    Arguments:
        info: The lock as read.
        now: The current time (timezone-aware).
        proc: Process facts.

    Returns:
        True when the owner is gone (pid dead, or alive with a different start time) or the
        lock is past its deadline. A corrupt lock is stale only once older than
        `CORRUPT_STALE_AFTER` (an unreadable file stays held; with no mtime it is never stale).
        A live owner with a matching start time inside its deadline is never stale. A live pid
        whose start time cannot be read is not judged reused.
    """
    if info.corrupt:
        return info.mtime is not None and now - info.mtime > CORRUPT_STALE_AFTER
    if not proc.pid_alive(info.pid):
        return True
    current = proc.start_time(info.pid)
    if current is not None and current != info.start_time:
        return True
    return info.deadline is not None and now > info.deadline


class LockHandle:
    """A lock this process created. Build one with `acquire`.

    Arguments:
        path: The lock file.
        pid: The owner pid recorded in the file.
        start_time: The owner start time recorded in the file.
        deadline: The deadline recorded in the file.
    """

    def __init__(self, path: Path, pid: int, start_time: str, deadline: datetime) -> None:
        self.path = path
        self.pid = pid
        self.start_time = start_time
        self.deadline = deadline

    def _owns(self) -> bool:
        info = read(self.path)
        return (
            info is not None
            and not info.corrupt
            and info.pid == self.pid
            and info.start_time == self.start_time
        )

    def set_phase(self, phase: str) -> None:
        """Rewrite the phase atomically (temp file in the same directory, then `os.replace`).

        The ownership check and the swap are not one atomic step. That is acceptable because
        only a stale-lock takeover removes a lock, and a live owner is never stale.

        Arguments:
            phase: The new phase.

        Raises:
            ValueError: If the phase is unknown.
            LockLost: If the file is gone, corrupt, or owned by someone else.
        """
        _check_phase(phase)
        if not self._owns():
            raise LockLost(f"{self.path.name} is no longer owned by this process")
        fd, tmp = tempfile.mkstemp(
            dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(_encode(self.pid, self.start_time, phase, self.deadline))
            os.chmod(tmp, _MODE)
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def release(self) -> None:
        """Remove the lock file, only if it still holds this handle's pid and start time.

        Another owner's lock, a corrupt file and a missing file are all left alone.
        """
        if self._owns():
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()


def acquire(path: Path, *, phase: str, deadline: datetime, proc: ProcInfo) -> LockHandle:
    """Create the lock file exclusively.

    Arguments:
        path: The lock file. Its directory must exist.
        phase: The starting phase.
        deadline: The hard deadline of this run (timezone-aware).
        proc: Process facts for this process's pid and start time.

    Returns:
        A handle owning the lock.

    Raises:
        ValueError: If the phase is unknown or the deadline is naive.
        LockHeld: If the file already exists, whatever it holds.
    """
    _check_phase(phase)
    _check_deadline(deadline)
    pid = proc.own_pid()
    start_time = proc.start_time(pid) or ""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _MODE)
    except FileExistsError as exc:
        raise LockHeld(f"{path.name} already exists") from exc
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), _MODE)
        handle.write(_encode(pid, start_time, phase, deadline))
    return LockHandle(path, pid, start_time, deadline)
