# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Production edges of the weekly run that do not depend on the pipeline (#53).

`ProcessSuiteRunner` is the production `window.SuiteRunner`: one `sotto-eval` child process per
attempt, so a stuck suite can really be killed before the restore brings the live engine up on
the same port. `bounded` wraps the window's `abandon` hook so a hanging hook cannot hold the
restore up. `stub_archive` and `eval_command` are small helpers for a dry run and the entry point.
"""

from __future__ import annotations

import contextlib
import gzip
import io
import logging
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from orchestrator.eval.autobump.config import DRAWS_PER_TASK, check_suite_settings
from orchestrator.eval.autobump.runner import minimal_environment
from orchestrator.eval.autobump.window import SuiteFailed
from orchestrator.eval.baseline import SUITE_VERSION, from_json
from orchestrator.eval.types import EvalReport
from orchestrator.model.tags import sanitize_tag

log = logging.getLogger(__name__)

DEFAULT_BOUND_SECONDS = 10.0
SUITE_SEED = 7
LOG_NAME = "last-suite.log"


def bounded(
    hook: Callable[[], None] | None, *, seconds: float = DEFAULT_BOUND_SECONDS
) -> Callable[[], None] | None:
    """Wrap a hook so it can never hold the caller for more than `seconds`.

    The window calls its `abandon` hook synchronously before the restore, so a hook that hangs
    would hold the restore up. The wrapped hook runs on a daemon thread and the caller waits for
    it only up to `seconds`. An exception in the hook is swallowed.

    Arguments:
        hook: The hook, or None.
        seconds: The longest the caller waits.

    Returns:
        The bounded hook, or None when there was none.
    """
    if hook is None:
        return None

    def run() -> None:
        with contextlib.suppress(Exception):
            hook()

    def call() -> None:
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(seconds)

    return call


class ProcessSuiteRunner:
    """The production `SuiteRunner`: one `sotto-eval` child process per attempt.

    It passes the fixed settings of the reference baselines (8 draws, seed 7, thinking off, no
    judge, `--emit-baseline`) and reads the written baseline back. The child's output goes to
    `<scratch>/last-suite.log` (overwritten each attempt, kept for the owner); only the exit code
    and fixed strings are logged.

    Arguments:
        command: The argv prefix that runs the eval CLI (see `eval_command`).
        ollama_host: The base URL of the candidate engine.
        timeout_seconds: Hard limit for one attempt; the child is killed past it.
        scratch: A directory for the baseline output and log of each attempt.
        env: The child environment; defaults to the minimal environment (no token or secret).
    """

    def __init__(
        self,
        *,
        command: Sequence[str],
        ollama_host: str,
        timeout_seconds: float,
        scratch: Path,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._command = list(command)
        self._host = ollama_host
        self._timeout = timeout_seconds
        self._scratch = scratch
        self._env = dict(minimal_environment() if env is None else env)
        self._proc: subprocess.Popen[bytes] | None = None
        self._guard = threading.Lock()

    def __call__(self, model: str, host_label: str) -> EvalReport:
        """Run one model's suite.

        Arguments:
            model: The model tag.
            host_label: The host label to record on the report.

        Returns:
            The complete report.

        Raises:
            SuiteFailed: The child failed to start, crashed, timed out, was cancelled, or wrote
                no valid report with the reference settings.
        """
        self._scratch.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(dir=self._scratch, prefix="suite-"))
        argv = [
            *self._command,
            "--model",
            model,
            "--host-label",
            host_label,
            "--ollama-host",
            self._host,
            "--samples",
            str(DRAWS_PER_TASK),
            "--seed",
            str(SUITE_SEED),
            "--emit-baseline",
            "--baseline-dir",
            str(out),
        ]
        try:
            with (self._scratch / LOG_NAME).open("wb") as child_log:
                try:
                    proc = subprocess.Popen(
                        argv,
                        env=self._env,
                        stdin=subprocess.DEVNULL,
                        stdout=child_log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                except (OSError, ValueError) as exc:
                    raise SuiteFailed("the suite process could not start") from exc
                with self._guard:
                    self._proc = proc
                try:
                    code = proc.wait(timeout=self._timeout)
                except subprocess.TimeoutExpired:
                    self._stop(proc)
                    raise SuiteFailed("the suite timed out") from None
            if code != 0:
                log.warning("suite: the child exited with code %d", code)
                raise SuiteFailed("the suite process failed")
            try:
                path = out / SUITE_VERSION / f"{sanitize_tag(model)}.json"
                report = from_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError) as exc:
                raise SuiteFailed("the suite wrote no readable report") from exc
            if check_suite_settings(report):
                raise SuiteFailed("the report settings differ from the baselines")
            return report
        finally:
            with self._guard:
                self._proc = None
            shutil.rmtree(out, ignore_errors=True)

    def cancel(self) -> None:
        """Stop the running child and its process group.

        This is the window's `abandon` hook. It can take up to two grace periods, so the caller
        bounds it (`bounded`); the weekly pipeline does.
        """
        with self._guard:
            proc = self._proc
        if proc is not None:
            self._stop(proc)

    @staticmethod
    def _stop(proc: subprocess.Popen[bytes], grace: float = 3.0) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if proc.poll() is not None:
                return  # already reaped: its pid may belong to someone else now
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, sig)
            try:
                proc.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                continue


def eval_command() -> list[str]:
    """The argv prefix that runs the `sotto-eval` entry point with this interpreter."""
    return [
        sys.executable,
        "-c",
        "import sys; from orchestrator.eval.cli import main; sys.exit(main())",
    ]


def stub_archive(version: str) -> bytes:
    """Build an engine archive whose `ollama` prints the version (for a dry run).

    Arguments:
        version: The version the stub reports.

    Returns:
        A gzip tar holding a top-level executable script named `ollama`.
    """
    script = f'#!/bin/sh\necho "ollama version is {version}"\n'.encode()
    buffer = io.BytesIO()
    # mtime=0 keeps the gzip header free of the clock, so the same version always gives the same
    # bytes (and the same sha256, which the install checks against the release digest).
    with (
        gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w") as tf,
    ):
        info = tarfile.TarInfo("ollama")
        info.size = len(script)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(script))
    return buffer.getvalue()
