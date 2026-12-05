# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the privacy policy page.

`docs/privacy.html` is the policy the Google Play listing links to. These tests pin
that it exists, passes the docs build, is linked from the pages people land on, has
the sections a store review looks for, names every network destination the software
contacts, and carries no em dash.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS_DIR = REPO_ROOT / "docs"
PRIVACY = DOCS_DIR / "privacy.html"
INDEX = DOCS_DIR / "index.html"
DOWNLOAD = DOCS_DIR / "download.html"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_docs.py"

REQUIRED_SECTIONS = ("summary", "phone", "mac", "network", "website", "permissions", "security")


@pytest.fixture(scope="module")
def html() -> str:
    assert PRIVACY.is_file(), "docs/privacy.html must exist"
    return PRIVACY.read_text(encoding="utf-8")


def test_privacy_page_passes_the_docs_build() -> None:
    spec = importlib.util.spec_from_file_location("build_docs", BUILD_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_docs"] = module
    spec.loader.exec_module(module)
    assert module.validate(DOCS_DIR) == []
    assert "privacy.html" in {p.name for p in DOCS_DIR.glob("*.html")}


def test_title_names_the_privacy_policy(html: str) -> None:
    assert "<title>sotto Privacy Policy</title>" in html


def test_home_page_footer_links_to_the_policy() -> None:
    home = INDEX.read_text(encoding="utf-8")
    footer = home.split("<footer", 1)[1]
    assert 'href="privacy.html"' in footer


@pytest.mark.skipif(not DOWNLOAD.is_file(), reason="the download page is not on this branch")
def test_download_page_footer_links_to_the_policy() -> None:
    footer = DOWNLOAD.read_text(encoding="utf-8").split("<footer", 1)[1]
    assert 'href="privacy.html"' in footer


@pytest.mark.parametrize("section", REQUIRED_SECTIONS)
def test_required_section_is_present(html: str, section: str) -> None:
    assert f'<section id="{section}">' in html


def test_contact_and_date_are_stated(html: str) -> None:
    assert "CONTACT_EMAIL" not in html
    assert "privacy@sotto.doyled-it.com" in html
    assert "https://github.com/hey-sotto/sotto/issues" in html
    assert re.search(r"Last updated [A-Z][a-z]+ \d{1,2}, \d{4}", html)


def test_every_network_destination_is_named(html: str) -> None:
    text = html.lower()
    for needle in (
        "relay.n0.iroh.link",
        "ollama",
        "searxng",
        "appcast.xml",
        "google play",
        "google fonts",
        "github",
    ):
        assert needle in text, f"the policy must name {needle}"


def test_claims_the_authors_receive_no_data(html: str) -> None:
    assert "no analytics" in html
    assert "none of your data" in html
    assert "no crash reporting" in html


def test_permissions_match_the_manifest(html: str) -> None:
    manifest = (REPO_ROOT / "app" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(
        encoding="utf-8"
    )
    pairs = {
        "RECORD_AUDIO": "Microphone",
        "CAMERA": "Camera",
        "INTERNET": "Network access",
        "POST_NOTIFICATIONS": "Notifications",
        "RECEIVE_BOOT_COMPLETED": "Run at start",
        "SEND_SMS": "Send SMS",
        "CALL_PHONE": "Phone call",
        "READ_CALENDAR": "Calendar",
        "READ_CONTACTS": "Contacts",
        "SET_ALARM": "Set alarm",
    }
    for permission, label in pairs.items():
        assert permission in manifest, f"{permission} left the manifest; update the policy"
        assert label in html, f"the policy must describe {permission} as {label}"
    # A permission the policy does not describe must not appear in the manifest.
    declared = set(re.findall(r'<uses-permission android:name="[\w.]*\.(\w+)"', manifest))
    covered = set(pairs) | {
        "ACCESS_NETWORK_STATE",
        "FOREGROUND_SERVICE",
        "FOREGROUND_SERVICE_SPECIAL_USE",
        "FOREGROUND_SERVICE_MICROPHONE",
        "WRITE_CALENDAR",
    }
    assert declared <= covered, f"undescribed permission(s): {sorted(declared - covered)}"


def test_no_script_no_tracker(html: str) -> None:
    assert "<script" not in html
    assert "analytics.js" not in html
    assert "gtag" not in html


def test_no_em_dash(html: str) -> None:
    assert "—" not in html
    assert "&mdash;" not in html
