# SPDX-License-Identifier: AGPL-3.0-or-later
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
