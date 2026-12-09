# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the autobump service clients and memory sampling (#53).

Fake runners and a fake HTTP client only: no real launchctl, network, Ollama or HOME.
"""

from __future__ import annotations

import plistlib
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.services import (
    Launchctl,
    MemorySampler,
    OllamaClient,
    UrllibHttp,
    live_env_from_plist,
    parse_footprint,
    parse_ps_rss,
    parse_swap_used,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


class FakeRunner:
    """Records argv and answers from a function of argv."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list[list[str]] = []

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        self.calls.append(list(argv))
        return self.answer(list(argv))


class FakeHttp:
    def __init__(self, replies: dict[str, dict]) -> None:
        self.replies = replies
        self.urls: list[str] = []

    def get_json(self, url: str, timeout: float) -> dict:
        self.urls.append(url)
        return self.replies[url]


def ok(text: str = "") -> RunResult:
    return RunResult(0, text)


def test_launchctl_builds_expected_argv_for_gui_domain(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    run = FakeRunner(lambda argv: ok())
    ctl = Launchctl(run, uid=501)
    ctl.stop("com.example.ollama")
    ctl.start("com.example.ollama")
    ctl.kickstart("com.example.ollama")
    ctl.submit_candidate("com.example.candidate", "/opt/o/bin/ollama", {"OLLAMA_KEEP_ALIVE": "-1"})
    ctl.remove("com.example.candidate")
    plist = str(tmp_path / "Library/LaunchAgents/com.example.ollama.plist")
    assert run.calls == [
        ["launchctl", "bootout", "gui/501/com.example.ollama"],
        ["launchctl", "bootstrap", "gui/501", plist],
        ["launchctl", "kickstart", "-k", "gui/501/com.example.ollama"],
        [
            "launchctl",
            "submit",
            "-l",
            "com.example.candidate",
            "--",
            "/usr/bin/env",
            "OLLAMA_KEEP_ALIVE=-1",
            "/opt/o/bin/ollama",
            "serve",
        ],
        ["launchctl", "remove", "com.example.candidate"],
    ]


def test_launchctl_loaded_and_list_labels() -> None:
    listing = "PID\tStatus\tLabel\n123\t0\tcom.example.ollama\n-\t0\tcom.example.ollama.extra\n"

    def answer(argv: list[str]) -> RunResult:
        if argv[1] == "print":
            return RunResult(0 if argv[2].endswith("/com.example.ollama") else 113, "")
        return ok(listing)

    ctl = Launchctl(FakeRunner(answer), uid=501)
    assert ctl.is_loaded("com.example.ollama") is True
    assert ctl.is_loaded("com.example.gone") is False
    assert ctl.list_labels() == ["com.example.ollama", "com.example.ollama.extra"]


def test_launchctl_failure_raises_without_secret_env() -> None:
    ctl = Launchctl(FakeRunner(lambda argv: RunResult(5, "boom")), uid=501)
    with pytest.raises(RuntimeError, match="bootout"):
        ctl.stop("com.example.ollama")


def test_live_env_read_from_plist(tmp_path: Path) -> None:
    path = tmp_path / "ollama.plist"
    path.write_bytes(
        plistlib.dumps(
            {
                "Label": "com.example.ollama",
                "EnvironmentVariables": {
                    "OLLAMA_KEEP_ALIVE": "-1",
                    "OLLAMA_MODELS": "/data/models",
                    "NUMERIC": 3,
                },
            }
        )
    )
    assert live_env_from_plist(path) == {
        "OLLAMA_KEEP_ALIVE": "-1",
        "OLLAMA_MODELS": "/data/models",
    }


def test_live_env_missing_section_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "x.plist"
    path.write_bytes(plistlib.dumps({"Label": "x"}))
    assert live_env_from_plist(path) == {}


def test_parse_footprint_sample() -> None:
    assert parse_footprint(fixture_text("footprint_sample.txt")) == 18 * 1024**3
    assert parse_footprint(fixture_text("footprint_small.txt")) == 512 * 1024**2
    assert parse_footprint(fixture_text("footprint_failure.txt")) is None
    assert parse_footprint("") is None


def test_parse_ps_and_swap() -> None:
    assert parse_ps_rss(fixture_text("ps_rss.txt")) == 1234560 * 1024
    assert parse_ps_rss("") is None
    assert parse_ps_rss("ps: no such process") is None
    assert parse_swap_used(fixture_text("swapusage.txt")) == int(1024.5 * 1024**2)
    assert parse_swap_used("garbage") == 0


def _sampler_runner(footprint_ok: bool, swap_used: list[str]):
    swaps = iter(swap_used)

    def answer(argv: list[str]) -> RunResult:
        if argv[0] == "footprint":
            if footprint_ok:
                return ok(fixture_text("footprint_sample.txt"))
            return RunResult(1, fixture_text("footprint_failure.txt"))
        if argv[0] == "ps":
            return ok(fixture_text("ps_rss.txt"))
        return ok(f"vm.swapusage: total = 4096.00M  used = {next(swaps)}M  free = 1.00M\n")

    return FakeRunner(answer)


def test_footprint_failure_falls_back_to_rss_and_records_source() -> None:
    good = MemorySampler(_sampler_runner(True, ["10.00"]))
    s = good.sample([4242])
    assert s.footprint_bytes == 18 * 1024**3
    assert good.source == "footprint"

    bad = MemorySampler(_sampler_runner(False, ["10.00"]))
    s = bad.sample([4242])
    assert s.footprint_bytes == 1234560 * 1024
    assert bad.source == "ps_rss"
    assert bad.peak == 1234560 * 1024


def test_peak_sums_the_tree_and_keeps_the_maximum() -> None:
    sizes = {"4242": "footprint_sample.txt", "4243": "footprint_small.txt"}

    def answer(argv: list[str]) -> RunResult:
        if argv[0] == "footprint":
            return ok(fixture_text(sizes[argv[2]]))
        return ok("vm.swapusage: total = 4096.00M  used = 1.00M  free = 1.00M\n")

    sampler = MemorySampler(FakeRunner(answer))
    first = sampler.sample([4242, 4243])
    assert first.footprint_bytes == 18 * 1024**3 + 512 * 1024**2
    sampler.sample([4243])
    assert sampler.peak == first.footprint_bytes


def test_swap_growth_is_relative_to_start() -> None:
    sampler = MemorySampler(_sampler_runner(True, ["100.00", "160.00", "90.00"]))
    assert sampler.sample([4242]).swap_growth_bytes == 0
    assert sampler.sample([4242]).swap_growth_bytes == 60 * 1024**2
    assert sampler.swap_growth == 60 * 1024**2
    sampler.sample([4242])
    assert sampler.swap_growth == 60 * 1024**2  # peak growth; a fall does not lower it


def test_ollama_client_version_and_ps() -> None:
    base = "http://127.0.0.1:11434"
    http = FakeHttp(
        {
            f"{base}/api/version": {"version": "0.40.21"},
            f"{base}/api/ps": {"models": [{"name": "gemma4:31b-mlx"}, {"model": "other:1b"}]},
        }
    )
    client = OllamaClient(base, http)
    assert client.version() == "0.40.21"
    assert client.resident_models() == ["gemma4:31b-mlx", "other:1b"]
    assert client.ready("gemma4:31b-mlx") is True
    assert client.ready("missing:1b") is False


def test_urllib_http_refuses_non_loopback() -> None:
    http = UrllibHttp()
    with pytest.raises(ValueError, match="loopback"):
        http.get_json("http://example.com/api/version", 1.0)
    with pytest.raises(ValueError, match="loopback"):
        http.get_json("http://192.168.1.5:11434/api/version", 1.0)
    with pytest.raises(ValueError, match="loopback"):
        http.get_json("file:///etc/passwd", 1.0)
