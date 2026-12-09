# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Lock files for the weekly run and the engine switch (#53).

Two lock files share one format: `run.lock` (taken by `run` and by `recover`) and `switch.lock`
(taken by the switcher, phase `switching`). Each is one JSON object with the owner `pid`, the
owner's process `start_time` (so a reused pid is not mistaken for the owner), the `phase` and the
hard `deadline`.

The sotto Mac app reads both files to stand back from Ollama while one is live
(`mac-app/Sources/Supervisor/AutobumpLock.swift`). Keep the file names, the directory
(`state.default_state_dir`) and this format in step with that reader.

This module only reads and writes lock files. It never kills a process and never deletes a lock
it does not own. `recover` takes a stale lock over with `take_over_stale` and then `acquire`.

Concurrency guarantee. Every mutation of an existing lock (`set_phase`, `release`,
`take_over_stale`) runs under an exclusive advisory `flock` on a sidecar file
`.<name>.guard` in the same directory (created on first use, never deleted). Under that guard each
one re-reads the file and acts only if its precondition still holds: the owner still holds the
lock (`set_phase`, `release`), or the lock is still stale by a fresh check (`take_over_stale`).
So an owner that is past its deadline, and was therefore taken over, can never overwrite or
delete its successor's lock: its next `set_phase` raises `LockLost` and its `release` does
nothing. `acquire` needs no guard because `O_CREAT|O_EXCL` is atomic. The guard is advisory and
covers cooperating processes of this module only, on a local filesystem. The guard file must
never be deleted or replaced while any process may use it: flock is per inode, so a new inode
would let two holders both succeed and the guarantee above would not hold. Nothing here removes
it. If it is removed by hand, mutual exclusion is lost until every process reopens it, so leave
it alone.

If the guard cannot be opened or created (missing directory, no write permission) the
mutators raise `LockError`, except `release`, which then returns without removing anything and
never raises (it runs in `finally` blocks and must not mask the original exception).

An unreadable lock file (a read error other than "missing") raises `LockUnreadable` from `read`
and `take_over_stale`, so the caller can report it. It is never silently treated as stale.

Staleness fails closed. A lock is stale only when its owner is provably gone (pid not alive, or
alive with a different start time) or it is past its recorded deadline. A lock file that cannot
be parsed (an empty or half-written file left by a crash between create and write) is held, not
stale, until it is older than `CORRUPT_STALE_AFTER`, because its owner might be alive and we
cannot tell. The bound is generous: longer than any run (the window is 6.5 hours).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from orchestrator.eval.autobump.runner import Runner

PHASES = frozenset({"discovering", "installing", "window", "restoring", "finishing", "switching"})
CORRUPT_STALE_AFTER = timedelta(hours=24)
_MODE = 0o600
_PS_ENV = {"LC_ALL": "C", "TZ": "UTC", "PATH": "/bin:/usr/bin"}


class LockHeld(Exception):
    """The lock file already exists, so another owner (or a crash) holds it."""


class LockError(Exception):
    """A lock operation could not run (the guard or the lock file cannot be opened)."""


class LockUnreadable(LockError):
    """The lock file exists but cannot be read (a permission or I/O error)."""


class LockLost(Exception):
    """This handle no longer owns the lock file (removed, replaced or unreadable)."""


class ProcInfo(Protocol):
    """Facts about processes, injected so tests never signal a real one."""

    def pid_alive(self, pid: int) -> bool:
        """Report whether a process with this pid exists."""
        ...

    def start_time(self, pid: int) -> str | None:
        """Return a stable start-time string for the pid, or None when unknown."""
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
            The start time as epoch seconds (text), from `ps` run with `LC_ALL=C` and
            `TZ=UTC` so the string cannot vary with locale or zone. Text `ps` prints in an
            unexpected shape is returned whitespace-normalized. None when `ps` fails or
            prints nothing.
        """
        result = self._runner(["ps", "-o", "lstart=", "-p", str(pid)], env=_PS_ENV)
        text = " ".join(result.output.split())
        if result.returncode != 0 or not text:
            return None
        try:
            parsed = datetime.strptime(text, "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
        except ValueError:
            return text
        return str(int(parsed.timestamp()))

    def own_pid(self) -> int:
        """Return this process's pid."""
        return os.getpid()


@dataclass(frozen=True)
class LockInfo:
    """The parsed contents of a lock file.

    Arguments:
        pid: The owner's pid (0 when the file is corrupt).
        start_time: The owner's start time as recorded. None when it was unknown at acquire
            time (then a start-time mismatch is never judged); empty when corrupt.
        phase: The recorded phase (empty when corrupt).
        deadline: The recorded hard deadline, timezone-aware (None when corrupt).
        corrupt: True when the file exists but is not a valid lock.
        mtime: The file's modification time, used only to age a corrupt lock.
    """

    pid: int
    start_time: str | None
    phase: str
    deadline: datetime | None
    corrupt: bool = False
    mtime: datetime | None = None


@contextlib.contextmanager
def _guard(path: Path) -> Iterator[None]:
    """Hold the exclusive advisory guard for one lock file while mutating it."""
    guard = path.parent / f".{path.name}.guard"
    try:
        fd = os.open(guard, os.O_RDWR | os.O_CREAT, _MODE)
    except OSError as exc:
        raise LockError(f"cannot open the guard for {path.name}: {exc.strerror}") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _check_phase(phase: str) -> None:
    if phase not in PHASES:
        raise ValueError(f"unknown lock phase {phase!r}; expected one of {sorted(PHASES)}")


def _check_deadline(deadline: datetime) -> None:
    if deadline.tzinfo is None:
        raise ValueError("lock deadline needs a timezone")


def _encode(pid: int, start_time: str | None, phase: str, deadline: datetime) -> bytes:
    body = {"pid": pid, "start_time": start_time, "phase": phase, "deadline": deadline.isoformat()}
    return (json.dumps(body) + "\n").encode()


def read(path: Path) -> LockInfo | None:
    """Read a lock file.

    Arguments:
        path: The lock file.

    Returns:
        None when there is no file. A `LockInfo` with `corrupt=True` when the file exists but
        is not a valid lock (so a caller treats it as held). Otherwise the parsed lock.

    Raises:
        LockUnreadable: If the file exists but cannot be read.
    """
    try:
        raw = path.read_bytes()
        mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LockUnreadable(f"{path.name} cannot be read: {exc.strerror}") from exc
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
        or not (start is None or isinstance(start, str))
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
        `CORRUPT_STALE_AFTER`. A live owner with a matching start time inside its deadline is
        never stale. An unknown start time (recorded or current) is never judged a mismatch.
    """
    if info.corrupt:
        return info.mtime is not None and now - info.mtime > CORRUPT_STALE_AFTER
    if not proc.pid_alive(info.pid):
        return True
    current = proc.start_time(info.pid)
    if current is not None and info.start_time is not None and current != info.start_time:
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

    def __init__(self, path: Path, pid: int, start_time: str | None, deadline: datetime) -> None:
        self.path = path
        self.pid = pid
        self.start_time = start_time
        self.deadline = deadline

    def _owns(self) -> bool:
        try:
            info = read(self.path)
        except LockUnreadable:
            return False
        return (
            info is not None
            and not info.corrupt
            and info.pid == self.pid
            and info.start_time == self.start_time
        )

    def set_phase(self, phase: str) -> None:
        """Rewrite the phase atomically (temp file in the same directory, then `os.replace`).

        Runs under the guard, so a takeover of a past-deadline lock cannot land between the
        ownership check and the swap.

        Arguments:
            phase: The new phase.

        Raises:
            ValueError: If the phase is unknown.
            LockLost: If the file is gone, corrupt, or owned by someone else.
            LockError: If the guard cannot be opened.
        """
        _check_phase(phase)
        with _guard(self.path):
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

        Another owner's lock, a corrupt file and a missing file are all left alone. It never
        raises: if the guard cannot be opened (missing or unwritable directory) or the unlink
        fails, nothing is removed and the call returns, so it is safe in a `finally`.
        """
        with contextlib.suppress(LockError, OSError), _guard(self.path):
            if self._owns():
                self.path.unlink(missing_ok=True)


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
    start_time = proc.start_time(pid)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _MODE)
    except FileExistsError as exc:
        raise LockHeld(f"{path.name} already exists") from exc
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), _MODE)
        handle.write(_encode(pid, start_time, phase, deadline))
    return LockHandle(path, pid, start_time, deadline)


def take_over_stale(path: Path, *, now: datetime, proc: ProcInfo) -> bool:
    """Remove a lock that is stale, so the caller can `acquire` it.

    The check is repeated under the guard, so a lock that stopped being stale since the
    caller last looked (its owner is alive again, or it was replaced) is left alone, and a
    past-deadline owner's `set_phase` cannot interleave with the removal.

    Arguments:
        path: The lock file.
        now: The current time (timezone-aware).
        proc: Process facts.

    Returns:
        True if a stale lock was removed. False if there is no lock or it is not stale.

    Raises:
        LockUnreadable: If the file exists but cannot be read.
        LockError: If the guard cannot be opened (missing or unwritable directory).
    """
    with _guard(path):
        info = read(path)
        if info is None or not is_stale(info, now=now, proc=proc):
            return False
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return True
