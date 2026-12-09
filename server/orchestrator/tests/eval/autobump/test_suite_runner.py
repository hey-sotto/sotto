# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the production suite runner and the bounded hook (#53). Real child processes only."""

from __future__ import annotations

import dataclasses
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from orchestrator.eval.autobump.suite_runner import ProcessSuiteRunner, bounded
from orchestrator.eval.autobump.window import SuiteFailed
from orchestrator.eval.baseline import to_json
from orchestrator.eval.types import EvalReport

from .fakes_weekly import RATES, MakeReport
from .test_pr import TOKEN_VALUE


def test_bounded_hook_returns_even_when_the_hook_hangs() -> None:
    release = threading.Event()
    hook = bounded(lambda: release.wait(20), seconds=0.2)
    assert hook is not None
    began = time.monotonic()
    hook()
    release.set()
    assert time.monotonic() - began < 3
    assert bounded(None) is None


def test_bounded_hook_swallows_errors() -> None:
    def boom() -> None:
        raise RuntimeError("no")

    hook = bounded(boom)
    assert hook is not None
    hook()


def _script(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "fake_eval.py"
    path.write_text(body, encoding="utf-8")
    return [sys.executable, str(path)]


COPY = (
    "import shutil, sys, pathlib\n"
    "a = sys.argv\n"
    "d = pathlib.Path(a[a.index('--baseline-dir') + 1]) / 'v1'\n"
    "d.mkdir(parents=True)\n"
    "shutil.copy(sys.argv[0].replace('fake_eval.py', 'out.json'), d / 'm.json')\n"
)


ARGV_SCRIPT = (
    "import json, os, pathlib, shutil, sys\n"
    "out = pathlib.Path(__file__).with_name('argv.json')\n"
    "out.write_text(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ)}))\n"
    "a = sys.argv\n"
    "d = pathlib.Path(a[a.index('--baseline-dir') + 1]) / 'v1'\n"
    "d.mkdir(parents=True)\n"
    "shutil.copy(pathlib.Path(__file__).with_name('out.json'), d / 'm.json')\n"
)


def test_process_suite_runner_reads_the_written_baseline(
    tmp_path: Path, make_report: MakeReport
) -> None:
    (tmp_path / "out.json").write_text(to_json(make_report("m", RATES)), encoding="utf-8")
    runner = ProcessSuiteRunner(
        command=_script(tmp_path, COPY),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    report = runner("m", "reference:mini-ollama-0.41.2")
    assert isinstance(report, EvalReport) and report.model_tag == "m"
    assert [p.name for p in (tmp_path / "scratch").iterdir()] == ["last-suite.log"]


def test_process_suite_runner_raises_on_a_crash_or_missing_report(tmp_path: Path) -> None:
    runner = ProcessSuiteRunner(
        command=_script(tmp_path, "import sys; sys.exit(3)\n"),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    with pytest.raises(SuiteFailed):
        runner("m", "x")
    quiet = ProcessSuiteRunner(
        command=_script(tmp_path, "pass\n"),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    with pytest.raises(SuiteFailed):
        quiet("m", "x")


def test_process_suite_runner_times_out_and_cancel_kills(tmp_path: Path) -> None:
    sleeper = _script(tmp_path, "import time; time.sleep(60)\n")
    timed = ProcessSuiteRunner(
        command=sleeper, ollama_host="h", timeout_seconds=0.5, scratch=tmp_path / "s1"
    )
    began = time.monotonic()
    with pytest.raises(SuiteFailed):
        timed("m", "x")
    assert time.monotonic() - began < 20

    runner = ProcessSuiteRunner(
        command=sleeper, ollama_host="h", timeout_seconds=60, scratch=tmp_path / "s2"
    )
    errors: list[BaseException] = []

    def work() -> None:
        try:
            runner("m", "x")
        except SuiteFailed as exc:
            errors.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    for _ in range(100):
        if runner._proc is not None:
            break
        time.sleep(0.05)
    runner.cancel()
    thread.join(20)
    assert not thread.is_alive()
    assert len(errors) == 1


def test_process_suite_runner_passes_the_fixed_settings_and_no_secret(
    tmp_path: Path, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN_VALUE)
    (tmp_path / "out.json").write_text(to_json(make_report("m", RATES)), encoding="utf-8")
    runner = ProcessSuiteRunner(
        command=_script(tmp_path, ARGV_SCRIPT),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    runner("m", "reference:mini-ollama-0.41.2")
    seen = json.loads((tmp_path / "argv.json").read_text())
    argv = seen["argv"]

    def value(flag: str) -> str:
        return argv[argv.index(flag) + 1]

    assert value("--model") == "m"
    assert value("--host-label") == "reference:mini-ollama-0.41.2"
    assert value("--ollama-host") == "http://127.0.0.1:11434"
    assert value("--samples") == "8" and value("--seed") == "7"
    assert "--emit-baseline" in argv
    assert not any("judge" in a or "think" in a for a in argv)
    assert TOKEN_VALUE not in " ".join(argv) + json.dumps(seen["env"])
    assert not any("TOKEN" in k or "SECRET" in k for k in seen["env"])


@pytest.mark.parametrize("flaw", ["draws", "judge"])
def test_process_suite_runner_rejects_a_report_with_other_settings(
    tmp_path: Path, make_report: MakeReport, flaw: str
) -> None:
    report = make_report("m", RATES)
    if flaw == "judge":
        report = dataclasses.replace(report, judge_model="judge:tag")
    else:
        report = dataclasses.replace(
            report,
            dimensions=[
                dataclasses.replace(
                    dim,
                    tasks=[
                        dataclasses.replace(t, stats=dataclasses.replace(t.stats, n=7))
                        for t in dim.tasks
                    ],
                )
                for dim in report.dimensions
            ],
        )
    (tmp_path / "out.json").write_text(to_json(report), encoding="utf-8")
    runner = ProcessSuiteRunner(
        command=_script(tmp_path, COPY),
        ollama_host="h",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    with pytest.raises(SuiteFailed):
        runner("m", "x")


def test_the_stub_archive_is_byte_identical_across_clock_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator.eval.autobump.suite_runner import stub_archive

    monkeypatch.setattr(time, "time", lambda: 1_000_000.0)
    first = stub_archive("0.41.2")
    monkeypatch.setattr(time, "time", lambda: 1_000_005.0)
    assert stub_archive("0.41.2") == first  # a gzip header holding the time broke the sha256
