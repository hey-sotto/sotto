# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the download page and the home page call to action.

`docs/download.html` is the one place a person gets Sotto. Its buttons point at
the newest published GitHub release through a small inline script, and fall back
to the releases page when the script cannot run, the request fails, or no
release is published yet. These tests pin that contract, the asset naming the
release pipeline produces, and the privacy rule that the page loads no
third-party script.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS_DIR = REPO_ROOT / "docs"
DOWNLOAD = DOCS_DIR / "download.html"
INDEX = DOCS_DIR / "index.html"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_docs.py"
RELEASES = "https://github.com/hey-sotto/sotto/releases"
PLAY = "https://play.google.com/store/apps/details?id=com.doyledit.sotto"


@pytest.fixture(scope="module")
def html() -> str:
    assert DOWNLOAD.is_file(), "docs/download.html must exist"
    return DOWNLOAD.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def script(html: str) -> str:
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert len(blocks) == 1, "the page carries exactly one inline script"
    return blocks[0]


def test_download_page_passes_the_docs_build() -> None:
    spec = importlib.util.spec_from_file_location("build_docs", BUILD_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_docs"] = module
    spec.loader.exec_module(module)
    assert module.validate(DOCS_DIR) == []
    assert "download.html" in {p.name for p in DOCS_DIR.glob("*.html")}


def test_page_title(html: str) -> None:
    assert "<title>Get Sotto</title>" in html


def test_home_hero_links_to_the_download_page() -> None:
    home = INDEX.read_text(encoding="utf-8")
    assert 'href="download.html"' in home
    assert "Download for Mac" in home
    assert "Apple Silicon. Also on Android." in home
    assert "https://github.com/hey-sotto/sotto" in home
    # The call to action repeats near the bottom of the page.
    assert home.count("Download for Mac") >= 2


def test_download_buttons_fall_back_to_the_releases_page(html: str) -> None:
    for name in ("mac", "apk"):
        match = re.search(rf'<a[^>]*data-asset="{name}"[^>]*>', html)
        assert match, f"a {name} download button must exist"
        assert f'href="{RELEASES}"' in match.group(0)
    assert f'href="{RELEASES}"' in html
    assert RELEASES + "/latest" not in html.split("<script", 1)[0]


def test_asset_patterns_match_release_asset_names(script: str) -> None:
    patterns = dict(re.findall(r"(\w+)Pattern\s*=\s*(/.+?/[a-z]*)\s*;", script))
    assert {"mac", "apk"} <= set(patterns), "the script names a pattern per asset"
    mac = re.compile(patterns["mac"].strip("/").rstrip("i"))
    apk = re.compile(patterns["apk"].strip("/").rstrip("i"))
    assert mac.search("Sotto-1.2.3.dmg")
    assert apk.search("sotto-1.2.3.apk")
    assert not mac.search("sotto-1.2.3.apk")
    assert not apk.search("Sotto-1.2.3.dmg")
    assert not mac.search("Sotto-1.2.3.dmg.sha256")


def test_script_reads_the_latest_release_api(script: str) -> None:
    assert "https://api.github.com/repos/hey-sotto/sotto/releases/latest" in script
    assert "browser_download_url" in script


def test_no_external_script_and_no_tracker(html: str) -> None:
    assert not re.findall(r"<script[^>]*\bsrc=", html)
    assert "analytics" not in html.lower()
    assert "gtag" not in html


def test_play_store_flag_defaults_to_false(script: str) -> None:
    assert re.search(r"const\s+PLAY_STORE_LIVE\s*=\s*false\s*;", script)
    assert PLAY in script or PLAY in Path(DOWNLOAD).read_text(encoding="utf-8")


def test_homebrew_command_and_copy_button(html: str) -> None:
    assert "brew install --cask hey-sotto/tap/sotto" in html
    assert re.search(r"<button[^>]*data-copy", html)
    assert "Copied" in html


def test_apple_silicon_only_wording(html: str) -> None:
    assert "Apple Silicon" in html
    assert "Intel" in html  # says plainly that Intel is not supported
    assert "/docs/" not in html


def test_application_id_matches_the_android_build() -> None:
    gradle = (REPO_ROOT / "app" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert 'applicationId = "com.doyledit.sotto"' in gradle


def test_home_page_shows_no_play_link_while_the_flag_is_false() -> None:
    # Play is not live. The home page must not promise it; the Play card lives on
    # download.html behind PLAY_STORE_LIVE.
    home = INDEX.read_text(encoding="utf-8")
    flag = re.search(
        r"const\s+PLAY_STORE_LIVE\s*=\s*(\w+)\s*;", DOWNLOAD.read_text(encoding="utf-8")
    )
    assert flag and flag.group(1) == "false"
    assert "play.google.com" not in home
    assert "Google Play" not in home


def test_home_phone_cta_leads_with_android() -> None:
    home = INDEX.read_text(encoding="utf-8")
    mobile = re.search(r'<div class="mobile">(.*?)</div>', home, re.S)
    assert mobile
    assert mobile.group(1).index("Download for Android") < mobile.group(1).index(
        "Get Sotto for Mac"
    )
