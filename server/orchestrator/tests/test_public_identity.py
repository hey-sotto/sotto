# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard: the tracked tree carries no private identity or Cloudflare id.

The public identity is the name ``doyled-it``. Two things must never be tracked: a copyright or
licensor line naming anyone else, and a Cloudflare account id or Access audience tag (those come
from the environment at deploy time). No author, maintainer or copyright
line may name anyone else. Nothing here reads git config or the environment, so
the checks run the same on CI, on the public repo and on any machine: they compare every author,
maintainer and copyright line in the identity-bearing files against a fixed allow list.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

ALLOWED_HOLDERS = {
    "doyled-it",
    "SOTTO contributors",
    "Free Software Foundation, Inc.",
    "the original authors",  # the vendored Gradle wrapper script
}

ACCOUNT_ID = re.compile(rb"account_id\"?\s*[:=]\s*\"?[0-9a-fA-F]{32}\b")
AUDIENCE_TAG = re.compile(rb"ACCESS_AUD\"?\s*[:=]\s*\"?[0-9a-fA-F]{64}\b")
HOLDER_LINE = re.compile(
    r"^\W*(?:Licensor:|Copyright\s*(?:\(c\)|\(C\)|©)?)\s*(?:20\d\d(?:-20\d\d)?\s+)?(?P<who>[^\n<]+?)\s*$"
)
# Prose in the AGPL text that follows the word Copyright but names no holder.
NOT_A_HOLDER = re.compile(r"^(?:\"|<|means|also|and |law|permission|holder|notice|treaty)")


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=True
    ).stdout
    return [name for name in out.decode().split("\0") if name]


def _read(name: str) -> bytes | None:
    path = REPO_ROOT / name
    return path.read_bytes() if path.is_file() and not path.is_symlink() else None


def cloudflare_ids(data: bytes) -> list[bytes]:
    """Account ids and audience tags written as a hex literal in raw file bytes."""
    return ACCOUNT_ID.findall(data) + AUDIENCE_TAG.findall(data)


def disallowed_holders(text: str) -> list[str]:
    """Licensor or copyright holders in ``text`` that are not on the allow list."""
    found = []
    for line in text.splitlines():
        m = HOLDER_LINE.match(line)
        if m is None:
            continue
        who = m.group("who").strip()
        if not who or NOT_A_HOLDER.match(who) or any(h in who for h in ALLOWED_HOLDERS):
            continue
        if line.strip().startswith(("Copyright", "Licensor", "# Copyright", "// Copyright")):
            found.append(who)
    return found


# Files that carry an author or copyright line: licences and notices, plists, build files, docs.
IDENTITY_FILE = re.compile(
    r"(?:^|/)(?:LICENSE[^/]*|NOTICE[^/]*|COPYING[^/]*|AUTHORS|[^/]*\.plist|build\.gradle(?:\.kts)?"
    r"|settings\.gradle(?:\.kts)?|gradle\.properties|Cargo\.toml|pyproject\.toml|Package\.swift"
    r"|package\.json|[^/]*\.podspec)$|^docs/.*\.(?:md|html)$|(?:^|/)README[^/]*$",
    re.I,
)
# An author-style key and its value, or a copyright mark anywhere on a line (a plist string).
AUTHOR_LINE = re.compile(
    r"(?i)(?:@author\b|\"?\bauthors?\"?\s*[:=]|\bmaintainers?\"?\s*[:=]|NSHumanReadableCopyright)\s*(?P<who>[^\n]*)"
)
COPYRIGHT_MARK = re.compile(
    r"Copyright\s*(?:\(c\)|\(C\)|©)\s*(?:20\d\d(?:-20\d\d)?\s+)?(?P<who>[^<\"\n]+)|"
    r"Copyright\s+20\d\d(?:-20\d\d)?\s+(?P<who2>[^<\"\n]+)"
)
PUBLIC_NAMES = ("doyled-it", "SOTTO")


def _allowed(who: str) -> bool:
    who = who.strip()
    return (
        not who
        or "<" in who  # a placeholder such as <name of author>
        or bool(NOT_A_HOLDER.match(who))
        or any(h in who for h in ALLOWED_HOLDERS | set(PUBLIC_NAMES))
    )


def foreign_identities(text: str) -> list[str]:
    """Author, maintainer and copyright names in ``text`` that are not on the allow list."""
    found = []
    for line in text.splitlines():
        for m in AUTHOR_LINE.finditer(line):
            who = m.group("who").strip(" \t[]{}\"',")
            if not _allowed(who) and not re.fullmatch(r"(?:name\s*=\s*)?", who):
                found.append(who)
        for m in COPYRIGHT_MARK.finditer(line):
            who = (m.group("who") or m.group("who2")).strip()
            if not _allowed(who):
                found.append(who)
    return found


def _identity_files() -> list[str]:
    return [name for name in _tracked_files() if IDENTITY_FILE.search(name)]


def test_the_cloudflare_matcher_catches_an_id_and_ignores_a_placeholder() -> None:
    assert cloudflare_ids(b'"account_id": "' + b"a1" * 16 + b'",')
    assert cloudflare_ids(b'"ACCESS_AUD": "' + b"0f" * 32 + b'"')
    assert not cloudflare_ids(b'"ACCESS_AUD": "<audience tag>"')
    assert not cloudflare_ids(b"CLOUDFLARE_ACCOUNT_ID: ${{ vars.CLOUDFLARE_ACCOUNT_ID }}")


def test_the_holder_matcher_flags_a_person_and_accepts_the_public_identity() -> None:
    assert disallowed_holders("Copyright (c) 2026 Some Person") == ["Some Person"]
    assert disallowed_holders("Licensor: Some Person") == ["Some Person"]
    assert disallowed_holders("# Copyright (C) 2026 SOTTO contributors") == []
    assert disallowed_holders("Copyright (c) 2026 doyled-it") == []
    assert disallowed_holders("Licensor: doyled-it") == []


def test_no_tracked_file_holds_a_cloudflare_account_id_or_audience_tag() -> None:
    offenders = [
        name
        for name in _tracked_files()
        if (data := _read(name)) is not None and cloudflare_ids(data)
    ]
    assert not offenders, f"Cloudflare id literal in: {offenders}"


def test_no_tracked_file_names_a_copyright_holder_but_the_public_identity() -> None:
    offenders = {}
    for name in _tracked_files():
        data = _read(name)
        if data is None or b"\0" in data:
            continue
        holders = disallowed_holders(data.decode("utf-8", "replace"))
        if holders:
            offenders[name] = holders
    assert not offenders, f"copyright or licensor line names someone else: {offenders}"


def test_the_identity_matcher_flags_any_other_name_and_accepts_the_public_one() -> None:
    found = foreign_identities('authors = [{ name = "Some Person" }]')
    assert len(found) == 1 and "Some Person" in found[0]
    assert foreign_identities("@author Some Person") == ["Some Person"]
    assert foreign_identities("Author: Some Person") == ["Some Person"]
    assert foreign_identities("<string>Copyright © 2026 Some Person</string>") == ["Some Person"]
    assert foreign_identities('authors = [{ name = "SOTTO" }]') == []
    assert foreign_identities("<string>Copyright © 2026 SOTTO contributors</string>") == []
    assert foreign_identities("Copyright (C) <year>  <name of author>") == []
    assert foreign_identities("Author: doyled-it") == []


def test_identity_files_name_no_author_or_holder_but_the_public_identity() -> None:
    files = _identity_files()
    assert "LICENSE" in files, (
        "the identity scan found no LICENSE: git ls-files or the matcher broke"
    )
    offenders = {}
    for name in files:
        data = _read(name)
        if data is None or b"\0" in data:
            continue
        found = foreign_identities(data.decode("utf-8", "replace"))
        if found:
            offenders[name] = found
    assert not offenders, f"author, maintainer or copyright line names someone else: {offenders}"
