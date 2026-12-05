# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the Google Play packaging notes in `packaging/play/`.

The listing text has hard store limits, the notes are public so they carry no
personal path, and the repository bans em dashes everywhere.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PLAY = REPO_ROOT / "packaging" / "play"
FILES = (
    "README.md",
    "policy-audit.md",
    "listing.md",
    "data-safety.md",
    "content-rating.md",
    "tester-call.md",
)


def _blocks(name: str) -> list[str]:
    return re.findall(r"```\n(.*?)```", (PLAY / name).read_text(encoding="utf-8"), re.S)


@pytest.mark.parametrize("name", FILES)
def test_note_exists_without_em_dash_or_private_path(name: str) -> None:
    text = (PLAY / name).read_text(encoding="utf-8")
    assert text.strip()
    assert "—" not in text
    assert "/Users/" not in text


def test_listing_fits_play_limits() -> None:
    name, short, full = _blocks("listing.md")[:3]
    assert len(name.strip()) <= 30
    assert len(short.strip()) <= 80
    assert len(full.strip()) <= 4000


def test_listing_states_the_mac_requirement() -> None:
    full = _blocks("listing.md")[2]
    assert "Apple silicon" in full
    assert "privacy.html" in full


def test_listing_uses_a_contact_placeholder() -> None:
    text = (PLAY / "listing.md").read_text(encoding="utf-8")
    assert "<CONTACT_EMAIL>" in text
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)


def test_tester_call_is_honest_about_the_requirements() -> None:
    text = (PLAY / "tester-call.md").read_text(encoding="utf-8")
    assert "<OPT_IN_LINK>" in text
    assert "14 days" in text
    assert "12" in text
    assert "Apple silicon" in text


def test_every_permission_in_the_manifest_is_audited() -> None:
    manifest = (REPO_ROOT / "app" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(
        encoding="utf-8"
    )
    audit = (PLAY / "policy-audit.md").read_text(encoding="utf-8")
    for permission in re.findall(r'<uses-permission android:name="[\w.]*\.(\w+)"', manifest):
        assert permission in audit, f"{permission} is in the manifest but not in policy-audit.md"
