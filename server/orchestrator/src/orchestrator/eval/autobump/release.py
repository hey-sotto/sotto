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

_TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)", re.ASCII)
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


def _parse_published(value: object) -> datetime | None:
    """Parse an ISO timestamp with an explicit offset to UTC, or None if absent or unusable."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return when.astimezone(UTC)


def _candidate(release: object) -> tuple[tuple[int, int, int], Candidate] | None:
    """Return the sort key and candidate for a qualifying release, or None.

    A release that is malformed in any way (not a dict, bad timestamp, bad digest) is skipped.
    """
    if not isinstance(release, dict):
        return None
    if release.get("draft") or release.get("prerelease"):
        return None
    tag = release.get("tag_name")
    parsed = parse_version(tag) if isinstance(tag, str) else None
    when = _parse_published(release.get("published_at"))
    if parsed is None or when is None:
        return None
    assets = release.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, dict) or asset.get("name") != ASSET_NAME:
            continue
        digest = asset.get("digest")
        match = _DIGEST.fullmatch(digest) if isinstance(digest, str) else None
        url = asset.get("browser_download_url")
        if match is None or not isinstance(url, str) or not url:
            return None
        return parsed, Candidate(tag[1:], when, url, match.group(1).lower())
    return None


def select_candidate(
    releases: list[Any],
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

    Raises:
        ValueError: If `now` is timezone naive or `pin` is not `X.Y.Z`.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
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
