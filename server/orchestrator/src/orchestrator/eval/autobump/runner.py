# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The command runner the autobump steps share (#53).

Every step that shells out takes a `Runner`, so tests inject a fake and the real tool uses
`SubprocessRunner`. A runner never raises for a failing command; it returns the exit code and the
combined output, and the caller decides what a failure means.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class RunResult:
    """The outcome of one command.

    Arguments:
        returncode: The exit code (a timeout or a missing program reports a non-zero code).
        output: Standard output and standard error, interleaved.
    """

    returncode: int
    output: str


class Runner(Protocol):
    """A callable that runs one command and reports how it ended."""

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        """Run a command.

        Arguments:
            argv: The program and its arguments (no shell is involved).
            cwd: The working directory, or None for the current one.
            env: The full environment for the child, or None for a copy of this process's.

        Returns:
            The exit code and combined output.
        """
        ...


class SubprocessRunner:
    """Run commands as real subprocesses, with no shell and a hard timeout.

    Arguments:
        timeout: Seconds a command may run before it is killed.
    """

    def __init__(self, timeout: float = 600.0) -> None:
        self.timeout = timeout

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        """Run a command; see `Runner.__call__`.

        Arguments:
            argv: The program and its arguments.
            cwd: The working directory.
            env: The full child environment; defaults to a copy of `os.environ`.

        Returns:
            The result. A timeout gives return code 124 and a missing program 127.
        """
        child_env = dict(os.environ) if env is None else dict(env)
        try:
            done = subprocess.run(
                list(argv),
                cwd=cwd,
                env=child_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            partial = exc.stdout if isinstance(exc.stdout, str) else ""
            return RunResult(124, f"{partial}\ntimed out after {self.timeout:g}s")
        except OSError as exc:
            return RunResult(127, f"could not run {argv[0]}: {exc}")
        return RunResult(done.returncode, done.stdout)
