# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the mac-mini LaunchAgent renderer (``deploy/mac-mini/render.sh``).

``install.sh`` renders the orchestrator plist from ``sotto-mini.env`` through
``sed``, so a value is untrusted text twice over: ``&`` and ``|`` are special in a
sed replacement, and ``&`` and ``<`` are special in a plist. These tests source the
renderer in a subshell and parse the result with ``plistlib``, so a mangled value or
an invalid plist fails the gate on any machine with bash, no ``launchctl`` needed.
"""

from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MAC_MINI = REPO_ROOT / "deploy" / "mac-mini"
TEMPLATE = MAC_MINI / "launchd" / "com.doyled-it.sotto.orchestrator.plist.template"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

BASE_ENV = {
    "SOTTO_HOME": "/Users/test/Library/Application Support/SOTTO",
    "ORCH_BIN": "/usr/local/bin/sotto-orchestrator",
    "SIDECAR_BIN": "/usr/local/bin/sotto-sidecar",
    "OLLAMA_BIN": "/opt/homebrew/bin/ollama",
    "DATABASE_URL": "sqlite+aiosqlite:////tmp/sotto.db",
    "PATH": "/usr/bin:/bin",
}


def _render(**extra: str) -> dict[str, str]:
    """Render the orchestrator template and return its EnvironmentVariables."""
    env = {**BASE_ENV, **extra}
    out = subprocess.run(
        ["bash", "-c", f'source "{MAC_MINI / "render.sh"}"; render "{TEMPLATE}"'],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    uncommented = re.sub(r"<!--.*?-->", "", out, flags=re.DOTALL)
    assert not re.search(r"@[A-Z_]+@", uncommented), "an unrendered @TOKEN@ would ship"
    return plistlib.loads(out.encode())["EnvironmentVariables"]


def test_tools_are_enabled_by_default() -> None:
    assert _render()["SOTTO_TOOLS_ENABLED"] == "1"


def test_tools_enabled_can_be_overridden() -> None:
    assert _render(SOTTO_TOOLS_ENABLED="0")["SOTTO_TOOLS_ENABLED"] == "0"


def test_unset_searxng_url_leaves_the_key_out() -> None:
    assert "SOTTO_SEARXNG_URL" not in _render()


def test_empty_searxng_url_leaves_the_key_out() -> None:
    assert "SOTTO_SEARXNG_URL" not in _render(SOTTO_SEARXNG_URL="")


def test_searxng_url_is_rendered_verbatim() -> None:
    url = "http://127.0.0.1:8888"
    assert _render(SOTTO_SEARXNG_URL=url)["SOTTO_SEARXNG_URL"] == url


def test_searxng_url_with_sed_and_xml_specials_survives() -> None:
    # `&` is the whole match in a sed replacement and an entity start in XML; `|` is
    # the sed delimiter; `<` and a backslash are special in one or the other.
    url = "http://search.local/s?a=1&b=2|c<d>\\e"
    assert _render(SOTTO_SEARXNG_URL=url)["SOTTO_SEARXNG_URL"] == url


def test_every_substituted_value_survives_sed_and_xml_specials() -> None:
    # `|` is the sed delimiter and a backslash escapes in sed; `&` is the whole match in
    # sed and an entity start in XML; `<` ends a tag. All must round-trip through plistlib.
    home = "/Users/a|b&c/Library/Application Support/SOTTO"
    db = "postgresql+psycopg://u:p|w@host/db?x=1&y=<2>\\z"
    env = _render(SOTTO_HOME=home, DATABASE_URL=db, SOTTO_ORCH_HOST="127.0.0.1|x&<")
    assert env["DATABASE_URL"] == db
    assert env["SOTTO_ORCH_HOST"] == "127.0.0.1|x&<"


# --- autobump LaunchAgents (#53) ---------------------------------------------

AUTOBUMP_ENV = {
    **BASE_ENV,
    "AUTOBUMP_BIN": "/usr/local/bin/autobump-cli",
    "SOTTO_REPO": "https://github.com/example/repo.git",
}
AUTOBUMP_LABELS = {
    "weekly": "com.doyled-it.sotto.autobump-weekly",
    "tend": "com.doyled-it.sotto.autobump-tend",
    "switch": "com.doyled-it.sotto.autobump-switch",
}
AUTOBUMP_SUBCOMMANDS = {"weekly": "run", "tend": "tend", "switch": "switch"}


def _autobump_template(kind: str) -> Path:
    return MAC_MINI / "launchd" / f"{AUTOBUMP_LABELS[kind]}.plist.template"


def _render_plist(template: Path, **extra: str) -> dict:
    env = {**AUTOBUMP_ENV, **extra}
    out = subprocess.run(
        ["bash", "-c", f'source "{MAC_MINI / "render.sh"}"; render "{template}"'],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    uncommented = re.sub(r"<!--.*?-->", "", out, flags=re.DOTALL)
    assert not re.search(r"@[A-Z_]+@", uncommented), "an unrendered @TOKEN@ would ship"
    return plistlib.loads(out.encode())


def _intervals(plist: dict) -> list[dict]:
    value = plist["StartCalendarInterval"]
    return value if isinstance(value, list) else [value]


@pytest.mark.parametrize("kind", ["weekly", "tend", "switch"])
def test_autobump_templates_parse_as_plists(kind: str) -> None:
    plist = _render_plist(_autobump_template(kind))
    assert plist["Label"] == AUTOBUMP_LABELS[kind]
    assert plist["ProgramArguments"] == [
        AUTOBUMP_ENV["AUTOBUMP_BIN"],
        AUTOBUMP_SUBCOMMANDS[kind],
    ]
    assert plist["RunAtLoad"] is False
    assert "KeepAlive" not in plist or plist["KeepAlive"] is False
    for key in ("StandardOutPath", "StandardErrorPath"):
        assert plist[key].startswith(BASE_ENV["SOTTO_HOME"] + "/logs/")


def test_switch_never_scheduled_on_sunday() -> None:
    intervals = _intervals(_render_plist(_autobump_template("switch")))
    assert sorted(i["Weekday"] for i in intervals) == [1, 2, 3, 4, 5, 6]
    assert all((i["Hour"], i["Minute"]) == (3, 30) for i in intervals)


def test_weekly_is_sunday_0030() -> None:
    intervals = _intervals(_render_plist(_autobump_template("weekly")))
    assert intervals == [{"Weekday": 0, "Hour": 0, "Minute": 30}]


def test_tend_is_daily() -> None:
    intervals = _intervals(_render_plist(_autobump_template("tend")))
    assert len(intervals) == 1 and "Weekday" not in intervals[0]
    assert "Hour" in intervals[0]


def test_autobump_tokens_survive_sed_and_xml_specials() -> None:
    odd_bin = "/opt/a|b&c/<x>\\bin/autobump-cli"
    odd_home = "/Users/a|b&c/Support/SOTTO"
    for kind in AUTOBUMP_LABELS:
        plist = _render_plist(_autobump_template(kind), AUTOBUMP_BIN=odd_bin, SOTTO_HOME=odd_home)
        assert plist["ProgramArguments"][0] == odd_bin
        assert plist["StandardOutPath"].startswith(odd_home + "/logs/")
    repo = "https://example.test/o/r.git?a=1&b=<2>|\\z"
    weekly = _render_plist(_autobump_template("weekly"), SOTTO_REPO=repo)
    assert weekly["EnvironmentVariables"]["SOTTO_REPO"] == repo


def test_only_the_agents_that_clone_get_the_remote() -> None:
    # weekly and switch call ensure_clone; tend only reads an existing clone.
    repo = "https://example.test/o/r.git"
    for kind in ("weekly", "switch"):
        plist = _render_plist(_autobump_template(kind), SOTTO_REPO=repo)
        assert plist["EnvironmentVariables"]["SOTTO_REPO"] == repo
    assert "EnvironmentVariables" not in _render_plist(_autobump_template("tend"))


def test_install_skips_autobump_agents_unless_enabled() -> None:
    script = (MAC_MINI / "install.sh").read_text()
    assert "SOTTO_AUTOBUMP:-0" in script
    assert re.search(r"autobump-\*|\*autobump\*|autobump-", script)
    # The autobump guard must come before the shared bootstrap call.
    guard = script.index("SOTTO_AUTOBUMP")
    assert guard < script.index("launchctl bootstrap")
    assert subprocess.run(["bash", "-n", str(MAC_MINI / "install.sh")]).returncode == 0
    assert subprocess.run(["bash", "-n", str(MAC_MINI / "render.sh")]).returncode == 0


def test_env_example_declares_the_autobump_tokens() -> None:
    text = (MAC_MINI / "sotto-mini.env.example").read_text()
    assert re.search(r"^AUTOBUMP_BIN=", text, flags=re.MULTILINE)
    assert re.search(r"^SOTTO_REPO=", text, flags=re.MULTILINE)
    assert re.search(r"^# SOTTO_AUTOBUMP=1", text, flags=re.MULTILINE)


def test_rendered_ollama_plist_invokes_the_link_path() -> None:
    example = (MAC_MINI / "sotto-mini.env.example").read_text()
    match = re.search(r"^OLLAMA_BIN=(.+)$", example, flags=re.MULTILINE)
    assert match, "the env example must set OLLAMA_BIN"
    ollama_bin = match.group(1).replace("<you>", "tester")
    template = MAC_MINI / "launchd" / "com.doyled-it.sotto.ollama.plist.template"
    plist = _render_plist(template, OLLAMA_BIN=ollama_bin)
    assert plist["ProgramArguments"][0] == "/Users/tester/.local/ollama/bin/ollama"
    assert "homebrew" not in ollama_bin.lower()


def test_install_boots_out_autobump_agents_when_disabled() -> None:
    script = (MAC_MINI / "install.sh").read_text()
    skip = script.index('"${SOTTO_AUTOBUMP:-0}" != "1"')
    block = script[skip : script.index("continue", skip)]
    assert 'launchctl bootout "$domain/$label"' in block
    assert "|| true" in block


def test_tend_hour_is_documented() -> None:
    template = _autobump_template("tend").read_text()
    assert "09:00" in re.search(r"<!--.*?-->", template, flags=re.DOTALL).group(0)
    env = (MAC_MINI / "sotto-mini.env.example").read_text()
    assert "tend" in env and "09:00" in env


def _run_install(tmp_path: Path, *args: str, autobump: str = "1") -> tuple[int, list[str], Path]:
    """Run a copy of install.sh under a scratch HOME with stubbed launchctl and plutil."""
    shutil.copytree(MAC_MINI, tmp_path / "mini", ignore=shutil.ignore_patterns("sotto-mini.env"))
    mini = tmp_path / "mini"
    home = tmp_path / "home"
    home.mkdir()
    (mini / "sotto-mini.env").write_text(
        f"SOTTO_HOME={home}/data\nSOTTO_AUTOBUMP={autobump}\n"
        "AUTOBUMP_BIN=/bin/autobump\nSOTTO_REPO=https://example.test/o/r.git\n"
    )
    stubs = tmp_path / "bin"
    stubs.mkdir()
    log = tmp_path / "launchctl.log"
    (stubs / "launchctl").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    (stubs / "plutil").write_text("#!/bin/sh\nexit 0\n")
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{stubs}:/usr/bin:/bin"}
    result = subprocess.run(
        ["bash", str(mini / "install.sh"), *args], env=env, capture_output=True, text=True
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result.returncode, calls, home


def test_autobump_only_touches_only_the_autobump_agents(tmp_path: Path) -> None:
    code, calls, home = _run_install(tmp_path, "--autobump-only")
    assert code == 0
    assert calls, "launchctl was never called"
    assert all("autobump-" in call for call in calls)
    assert not any(
        label in call for call in calls for label in ("orchestrator", "sidecar", "ollama")
    )
    written = sorted(p.name for p in (home / "Library" / "LaunchAgents").iterdir())
    assert written == [
        "com.doyled-it.sotto.autobump-switch.plist",
        "com.doyled-it.sotto.autobump-tend.plist",
        "com.doyled-it.sotto.autobump-weekly.plist",
    ]
    assert not (home / "data" / "secrets").exists()


def test_autobump_only_requires_the_autobump_flag(tmp_path: Path) -> None:
    code, calls, _ = _run_install(tmp_path, "--autobump-only", autobump="0")
    assert code == 1
    assert calls == []


def test_install_rejects_an_unknown_argument(tmp_path: Path) -> None:
    code, calls, _ = _run_install(tmp_path, "--bogus")
    assert code == 2
    assert calls == []
