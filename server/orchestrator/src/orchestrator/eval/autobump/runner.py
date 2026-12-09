# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The command runner the autobump steps share (#53).

Every step that shells out takes a `Runner`, so tests inject a fake and the real tool uses
`SubprocessRunner`. A runner never raises for a failing command; it returns the exit code and the
combined output, and the caller decides what a failure means.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

# Variables a child may inherit when the caller gives no environment. Nothing else (tokens,
# keys, proxy settings) is passed on.
_INHERITED = ("PATH", "HOME", "LANG")
_INHERITED_PREFIXES = ("UV_",)


@dataclass(frozen=True)
class RunResult:
    """The outcome of one command.

    Arguments:
        returncode: The exit code (a timeout or a missing program reports a non-zero code).
        output: Standard output and standard error, interleaved.
        timed_out: True when the command was killed for running past its timeout.
    """

    returncode: int
    output: str
    timed_out: bool = False


class Runner(Protocol):
    """A callable that runs one command and reports how it ended."""

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        """Run a command.

        Arguments:
            argv: The program and its arguments (no shell is involved).
            cwd: The working directory, or None for the current one.
            env: The full environment for the child, or None for `minimal_environment()`.
            input: Text written to the child's standard input, or None to leave it inherited.
                Used to hand a secret to a tool without putting it on a command line.

        Returns:
            The exit code and combined output.
        """
        ...


def minimal_environment() -> dict[str, str]:
    """Build the environment a child gets when the caller gives none.

    Returns:
        `PATH`, `HOME` and `LANG` plus every `UV_*` variable, each only if this process has
        it set. No other variable is passed on, so tokens and keys do not reach a child.
    """
    return {
        key: value
        for key, value in os.environ.items()
        if key in _INHERITED or key.startswith(_INHERITED_PREFIXES)
    }


def _decode(data: str | bytes | None) -> str:
    """Turn captured output into text.

    Arguments:
        data: Text, bytes (decoded as UTF-8 with replacement) or None.

    Returns:
        The text, empty for None.
    """
    if data is None:
        return ""
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data


class SubprocessRunner:
    """Run commands as real subprocesses, with no shell and a hard timeout.

    Each child leads its own session, so a timeout kills the whole process group (a grandchild
    holding the output pipe cannot keep the call alive).

    Arguments:
        timeout: Seconds a command may run before it is stopped.
        kill_grace: Seconds between the polite stop (SIGTERM) and SIGKILL, and the bound on
            collecting output after each.
    """

    def __init__(self, timeout: float = 600.0, kill_grace: float = 2.0) -> None:
        self.timeout = timeout
        self.kill_grace = kill_grace

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        """Run a command; see `Runner.__call__`.

        Arguments:
            argv: The program and its arguments.
            cwd: The working directory.
            env: The full child environment; defaults to `minimal_environment()`.
            input: Text for the child's standard input (None leaves stdin inherited).

        Returns:
            The result. A timeout gives return code 124 and `timed_out` set, a missing
            program or an invalid argument list gives 127.
        """
        if not argv:
            return RunResult(127, "no command given")
        child_env = minimal_environment() if env is None else dict(env)
        try:
            proc = subprocess.Popen(
                list(argv),
                cwd=cwd,
                env=child_env,
                stdin=subprocess.PIPE if input is not None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            return RunResult(127, f"could not run {argv[0]}: {exc}")
        try:
            out, _ = proc.communicate(
                input=input.encode() if input is not None else None, timeout=self.timeout
            )
        except subprocess.TimeoutExpired as exc:
            partial = _decode(exc.output)
            out = self._stop(proc)
            note = f"timed out after {self.timeout:g}s"
            return RunResult(124, f"{_decode(out) or partial}\n{note}", timed_out=True)
        return RunResult(proc.returncode, _decode(out))

    def _stop(self, proc: subprocess.Popen[bytes]) -> bytes | None:
        """Stop the child's process group and collect what it printed, within bounded time."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, sig)
            try:
                out, _ = proc.communicate(timeout=self.kill_grace)
                return out
            except subprocess.TimeoutExpired:
                continue
        if proc.stdout is not None:
            proc.stdout.close()
        return None
