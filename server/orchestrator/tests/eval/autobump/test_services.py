# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the autobump service clients and memory sampling (#53).

Fake runners and a fake HTTP client only: no real launchctl, network, Ollama or HOME.
"""

from __future__ import annotations

import plistlib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.services import (
    Launchctl,
    MemorySampler,
    OllamaClient,
    Sample,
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

    def __init__(self, answer: Callable[[list[str]], RunResult]) -> None:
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


def test_launchctl_failure_raises_and_error_omits_env_values() -> None:
    marker = "hunter2-marker"
    ctl = Launchctl(FakeRunner(lambda argv: RunResult(5, f"failed: {' '.join(argv)}")), uid=501)
    with pytest.raises(RuntimeError, match="submit") as info:
        ctl.submit_candidate("com.example.c", "/opt/o/ollama", {"OLLAMA_HOST": marker})
    assert marker not in str(info.value)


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


def _sampler_runner(footprint_ok: bool, swap_used: list[str]) -> FakeRunner:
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
            f"{base}/api/version": {"version": "0.99.1"},
            f"{base}/api/ps": {"models": [{"name": "gemma4:31b-mlx"}, {"model": "other:1b"}]},
        }
    )
    client = OllamaClient(base, http)
    assert client.version() == "0.99.1"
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


@pytest.mark.parametrize("label", ["-x", "../../x", "a/b", "..", ".hidden", "", "a b", "a\nb"])
def test_launchctl_rejects_bad_labels(label: str, tmp_path: Path) -> None:
    run = FakeRunner(lambda argv: ok())
    ctl = Launchctl(run, uid=501, agents_dir=tmp_path)
    for call in (
        ctl.stop,
        ctl.start,
        ctl.kickstart,
        ctl.remove,
        ctl.is_loaded,
        lambda lb: ctl.submit_candidate(lb, "/opt/o/ollama", {}),
    ):
        with pytest.raises(ValueError, match="label"):
            call(label)
    assert run.calls == []


@pytest.mark.parametrize(
    ("binary", "env"),
    [
        ("ollama", {}),
        ("-i", {}),
        ("/opt/o/ollama", {"-i": "1"}),
        ("/opt/o/ollama", {"A=B": "1"}),
        ("/opt/o/ollama", {"": "1"}),
        ("/opt/o/ollama", {"A": "x\ny"}),
        ("/opt/o/ollama", {"A": "x\0y"}),
    ],
)
def test_submit_candidate_validates_binary_and_env(binary: str, env: dict[str, str]) -> None:
    run = FakeRunner(lambda argv: ok())
    with pytest.raises(ValueError):
        Launchctl(run, uid=501).submit_candidate("com.example.c", binary, env)
    assert run.calls == []


def test_live_env_allowlists_and_drops_secrets(tmp_path: Path) -> None:
    path = tmp_path / "ollama.plist"
    env = {
        "OLLAMA_KEEP_ALIVE": "-1",
        "OLLAMA_API_TOKEN": "t0k",
        "OLLAMA_SECRET_THING": "s",
        "OLLAMA_SIGNING_KEY": "k",
        "ollama_password": "p",
        "OLLAMA_CREDENTIALS": "c",
        "HOME": "/h",
        "PATH": "/usr/bin",
        "LANG": "C",
        "GITHUB_TOKEN": "g",
        "HTTPS_PROXY": "http://u:p@proxy",
        "UNRELATED": "x",
    }
    path.write_bytes(plistlib.dumps({"EnvironmentVariables": env}))
    assert live_env_from_plist(path) == {
        "OLLAMA_KEEP_ALIVE": "-1",
        "HOME": "/h",
        "PATH": "/usr/bin",
        "LANG": "C",
    }


@pytest.mark.parametrize(
    "text",
    [
        "Footprint: .. MB",
        "Footprint: . GB",
        "Footprint: 1.2.3 MB",
        "Footprint: MB",
        "\x00\xff",
        "Footprint: 1e999 GB",
    ],
)
def test_parse_footprint_junk_returns_none(text: str) -> None:
    assert parse_footprint(text) is None


@pytest.mark.parametrize(
    "text", ["used = . M", "used = .. G", "used = M", "used = 1.2.3M", "\x00", "used = 1e9999 M"]
)
def test_parse_swap_junk_is_safe(text: str) -> None:
    assert parse_swap_used(text) == 0


@pytest.mark.parametrize("text", ["-5", "1.5", "1e9", "\x00", "12 34", "  \n", "٣"])
def test_parse_ps_junk_returns_none(text: str) -> None:
    assert parse_ps_rss(text) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:11434",
        "http://10.0.0.5:11434",
        "https://127.0.0.1:11434",
        "ftp://localhost",
    ],
)
def test_ollama_client_refuses_non_loopback_base(url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        OllamaClient(url, FakeHttp({}))


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:11434", "http://[::1]:11434", "http://localhost:11434"]
)
def test_ollama_client_accepts_loopback_base(url: str) -> None:
    OllamaClient(url, FakeHttp({}))


def test_ollama_client_handles_odd_bodies() -> None:
    base = "http://127.0.0.1:11434"
    http = FakeHttp(
        {f"{base}/api/version": {}, f"{base}/api/ps": {"models": [{"x": 1}, {"name": "a:1"}]}}
    )
    client = OllamaClient(base, http)
    with pytest.raises(RuntimeError, match="version"):
        client.version()
    assert client.resident_models() == ["a:1"]


def test_urllib_http_disables_proxies_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    seen: dict[str, object] = {}

    class Resp:
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"ok": 1}'

    class Opener:
        def open(self, url: str, timeout: float) -> Resp:
            seen["url"] = url
            return Resp()

    def fake_build(*handlers: object) -> Opener:
        seen["handlers"] = handlers
        return Opener()

    monkeypatch.setattr(urllib.request, "build_opener", fake_build)
    assert UrllibHttp().get_json("http://127.0.0.1:1/x", 1.0) == {"ok": 1}
    handlers = seen["handlers"]
    proxy = [h for h in handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert proxy and proxy[0].proxies == {}
    redirect = [h for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert redirect
    with pytest.raises(urllib.error.HTTPError):
        redirect[0].redirect_request(
            urllib.request.Request("http://127.0.0.1:1/x"), None, 302, "Found", {}, "http://evil/"
        )


def test_all_pids_failing_is_not_a_reading() -> None:
    def answer(argv: list[str]) -> RunResult:
        if argv[0] in ("footprint", "ps"):
            return RunResult(1, "gone")
        return ok("vm.swapusage: total = 4096.00M  used = 5.00M  free = 1.00M\n")

    sampler = MemorySampler(FakeRunner(answer))
    s = sampler.sample([4242])
    assert isinstance(s, Sample)
    assert s.valid is False
    assert sampler.peak == 0
    assert sampler.source == "none"


def test_live_env_secret_filter_is_case_insensitive_and_prefix_is_case_sensitive(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ollama.plist"
    env = {
        "OLLAMA_api_token": "a",
        "OLLAMA_Secret_Thing": "b",
        "OLLAMA_Pass_Word": "c",  # not a secret word once split; kept
        "ollama_keep_alive": "d",  # prefix match is case-sensitive: dropped
        "OLLAMA_KEEP_ALIVE": "-1",
    }
    path.write_bytes(plistlib.dumps({"EnvironmentVariables": env}))
    assert live_env_from_plist(path) == {"OLLAMA_Pass_Word": "c", "OLLAMA_KEEP_ALIVE": "-1"}


def test_parse_huge_numbers_do_not_raise() -> None:
    huge = "9" * 400
    assert parse_footprint(f"Footprint: {huge} MB") is None
    assert parse_swap_used(f"used = {huge} M") == 0
