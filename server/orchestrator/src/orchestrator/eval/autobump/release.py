# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pick the Ollama release the autobump should try next (#53).

A release qualifies when it is a published, non-prerelease `vX.Y.Z` tag, old enough, carries the
macOS archive with a sha256 digest, is newer than the pin, and was not attempted before. The
highest version wins, never the latest date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# Confirm against the current release at build time (spec section 2).
ASSET_NAME = "ollama-darwin.tgz"

_TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
_DIGEST = re.compile(r"sha256:([0-9a-fA-F]{64})")


@dataclass(frozen=True)
class Candidate:
    """A release the autobump may install.

    Arguments:
        version: The version without the leading `v`, such as `0.40.19`.
        published_at: When the release was published (UTC).
        asset_url: Download URL of the macOS archive.
        sha256: Hex digest of the archive, without the `sha256:` prefix.
    """

    version: str
    published_at: datetime
    asset_url: str
    sha256: str


def parse_version(tag: str) -> tuple[int, int, int] | None:
    """Parse a `vX.Y.Z` tag into numbers, or None for anything else.

    Arguments:
        tag: A release tag name.
    """
    match = _TAG.fullmatch(tag)
    if match is None:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def _candidate(release: dict[str, Any]) -> tuple[tuple[int, int, int], Candidate] | None:
    if release.get("draft") or release.get("prerelease"):
        return None
    tag = str(release.get("tag_name", ""))
    parsed = parse_version(tag)
    published = release.get("published_at")
    if parsed is None or not published:
        return None
    for asset in release.get("assets") or []:
        if asset.get("name") != ASSET_NAME:
            continue
        digest = _DIGEST.fullmatch(str(asset.get("digest") or ""))
        url = asset.get("browser_download_url")
        if digest is None or not url:
            return None
        when = datetime.fromisoformat(str(published).replace("Z", "+00:00")).astimezone(UTC)
        return parsed, Candidate(tag[1:], when, str(url), digest.group(1).lower())
    return None


def select_candidate(
    releases: list[dict[str, Any]],
    *,
    pin: str,
    now: datetime,
    min_age_days: int,
    attempted: frozenset[str],
) -> Candidate | None:
    """Return the highest qualifying release, or None.

    Arguments:
        releases: Decoded GitHub releases API entries.
        pin: The current engine pin, such as `0.40.19`.
        now: The run time (timezone aware).
        min_age_days: Minimum days since publication.
        attempted: Versions already tried, which are skipped.
    """
    pinned = parse_version(f"v{pin}")
    if pinned is None:
        raise ValueError(f"pin is not X.Y.Z: {pin!r}")
    cutoff = now - timedelta(days=min_age_days)
    best: tuple[tuple[int, int, int], Candidate] | None = None
    for release in releases:
        found = _candidate(release)
        if found is None:
            continue
        key, cand = found
        if key <= pinned or cand.published_at > cutoff or cand.version in attempted:
            continue
        if best is None or key > best[0]:
            best = found
    return best[1] if best else None
