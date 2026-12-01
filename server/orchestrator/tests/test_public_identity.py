# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard: the tracked tree carries no private identity or Cloudflare id.

The public identity is the name ``doyled-it``. Two things must never be tracked: a copyright or
licensor line naming anyone else, and a Cloudflare account id or Access audience tag (those come
from the environment at deploy time). On a machine whose git config holds a real name, the
tracked tree must not hold that name either. The real name is read at runtime and never written
here, so this file does not contain it.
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


def _git_config(key: str) -> str:
    result = subprocess.run(["git", "config", key], capture_output=True, text=True, cwd=REPO_ROOT)
    return result.stdout.strip()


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


def test_the_local_git_identity_is_not_in_the_tracked_tree() -> None:
    name = _git_config("user.name")
    if len(name.split()) < 2 or name in ALLOWED_HOLDERS:
        return  # CI or a machine with no personal name configured: nothing to look for
    needle = re.compile(re.escape(name).replace(r"\ ", r"\s+").encode(), re.I)
    offenders = [
        n for n in _tracked_files() if (data := _read(n)) is not None and needle.search(data)
    ]
    assert not offenders, f"the configured author name appears in {len(offenders)} tracked files"
