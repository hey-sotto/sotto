# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Release selection for the engine autobump (#53)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump.release import (
    ASSET_NAME,
    Candidate,
    parse_version,
    select_candidate,
)

FIXTURE = Path(__file__).parent / "fixtures" / "releases.json"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
NONE: frozenset[str] = frozenset()


def _releases(*tags: str) -> list[dict[str, Any]]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [r for r in data if r["tag_name"] in tags]


@pytest.mark.parametrize(
    ("tags", "pin", "attempted", "expected"),
    [
        (("v0.91.0",), "0.90.0", NONE, None),  # prerelease flag
        (("v0.91.1",), "0.90.0", NONE, None),  # draft
        (("v0.91.2-rc1",), "0.90.0", NONE, None),  # -rc tag, both flags false
        (("v0.92.0",), "0.90.0", NONE, None),  # 71h59m old
        (("v0.92.1",), "0.90.0", NONE, "0.92.1"),  # exactly 72h
        (("v0.90.9", "v0.90.10"), "0.90.0", NONE, "0.90.10"),  # numeric compare
        (("v0.90.10", "v0.89.9"), "0.80.0", NONE, "0.90.10"),  # newer backport loses
        (("v0.90.5",), "0.90.5", NONE, None),  # equal to pin
        (("v0.90.5",), "0.90.9", NONE, None),  # older than pin
        (("v0.93.0",), "0.90.0", NONE, None),  # missing asset
        (("v0.93.1",), "0.90.0", NONE, None),  # missing digest
        ((), "0.90.0", NONE, None),  # empty list
        (("v0.90.9", "v0.90.10"), "0.90.0", frozenset({"0.90.10"}), "0.90.9"),
    ],
)
def test_select_candidate(
    tags: tuple[str, ...], pin: str, attempted: frozenset[str], expected: str | None
) -> None:
    got = select_candidate(_releases(*tags), pin=pin, now=NOW, min_age_days=3, attempted=attempted)
    assert (got.version if got else None) == expected


def test_candidate_fields() -> None:
    got = select_candidate(
        _releases("v0.92.1"), pin="0.90.0", now=NOW, min_age_days=3, attempted=NONE
    )
    assert isinstance(got, Candidate)
    assert got.published_at == datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    assert got.asset_url.endswith(f"/v0.92.1/{ASSET_NAME}")
    assert len(got.sha256) == 64
    assert not got.sha256.startswith("sha256:")


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("v0.40.10", (0, 40, 10)),
        ("0.40.10", None),
        ("v0.40.10-rc1", None),
        ("v0.40", None),
        ("v0.40.10.1", None),
        ("", None),
        ("v0.40.10\n", None),
        (" v0.40.10", None),
        ("V0.40.10", None),
        ("v0.40.10 ", None),
        ("v\u0660.\u0664\u0660.\u0661", None),
    ],
)
def test_parse_version(tag: str, expected: tuple[int, int, int] | None) -> None:
    assert parse_version(tag) == expected


def _rel(**over: Any) -> dict[str, Any]:
    """A qualifying synthetic release at 0.95.0, with fields overridden by `over`."""
    release: dict[str, Any] = {
        "tag_name": "v0.95.0",
        "draft": False,
        "prerelease": False,
        "created_at": "2026-11-20T09:00:00Z",
        "published_at": "2026-11-20T09:00:00Z",
        "assets": [
            {
                "name": ASSET_NAME,
                "browser_download_url": "https://example.invalid/v0.95.0/" + ASSET_NAME,
                "digest": "sha256:" + "ab" * 32,
            }
        ],
    }
    release.update(over)
    return release


def _pick(releases: list[Any], **over: Any) -> Candidate | None:
    kwargs: dict[str, Any] = {
        "pin": "0.90.0",
        "now": NOW,
        "min_age_days": 3,
        "attempted": NONE,
    }
    kwargs.update(over)
    return select_candidate(releases, **kwargs)


def _with_digest(digest: Any) -> dict[str, Any]:
    release = _rel()
    release["assets"][0]["digest"] = digest
    return release


@pytest.mark.parametrize(
    "digest",
    [
        "sha256:" + "a" * 63,
        "sha256:" + "a" * 65,
        "sha256:" + "g" * 64,
        "a" * 64,
        "sha512:" + "a" * 64,
        "",
        "sha256:" + "a" * 64 + "\n",
        None,
        123,
    ],
)
def test_malformed_digest_rejects_release(digest: Any) -> None:
    assert _pick([_with_digest(digest)]) is None


def test_uppercase_digest_is_lowercased() -> None:
    got = _pick([_with_digest("sha256:" + "AB" * 32)])
    assert got is not None
    assert got.sha256 == "ab" * 32


def test_published_at_is_used_not_created_at() -> None:
    old_created_fresh_published = _rel(
        created_at="2026-11-01T00:00:00Z", published_at="2026-12-08T11:00:00Z"
    )
    assert _pick([old_created_fresh_published]) is None
    fresh_created_old_published = _rel(
        created_at="2026-12-08T11:00:00Z", published_at="2026-11-20T09:00:00Z"
    )
    got = _pick([fresh_created_old_published])
    assert got is not None
    assert got.published_at == datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "published",
    ["2026-11-20T09:00:00", "not a date", "", None, 5, "2026-11-20"],
)
def test_bad_published_at_skips_only_that_release(published: Any) -> None:
    bad = _rel(tag_name="v0.99.0", published_at=published)
    got = _pick([bad, _rel()])
    assert got is not None
    assert got.version == "0.95.0"


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone"):
        _pick([_rel()], now=datetime(2026, 12, 8, 12, 0))


def test_trailing_newline_tag_is_not_a_candidate() -> None:
    assert _pick([_rel(tag_name="v0.95.0\n")]) is None


def test_every_candidate_attempted_returns_none() -> None:
    releases = _releases("v0.90.9", "v0.90.10")
    assert _pick(releases, attempted=frozenset({"0.90.9", "0.90.10"})) is None


@pytest.mark.parametrize("pin", ["0.40", "0.40.19\n", "v0.40.19", "", "abc"])
def test_invalid_pin_raises(pin: str) -> None:
    with pytest.raises(ValueError, match="pin"):
        _pick([_rel()], pin=pin)


def test_non_dict_entries_are_skipped() -> None:
    bad_asset = _rel(tag_name="v0.99.0")
    bad_asset["assets"] = ["junk", None, 3]
    got = _pick(["junk", None, 7, [], bad_asset, _rel()])
    assert got is not None
    assert got.version == "0.95.0"


def test_bad_duplicate_asset_does_not_hide_a_valid_one() -> None:
    release = _rel()
    bad = dict(release["assets"][0], digest="sha256:zz")
    release["assets"].insert(0, bad)
    got = _pick([release])
    assert got is not None
    assert got.sha256 == "ab" * 32


def test_bad_url_duplicate_asset_does_not_hide_a_valid_one() -> None:
    release = _rel()
    release["assets"].insert(0, dict(release["assets"][0], browser_download_url=""))
    assert _pick([release]) is not None


def test_all_matching_assets_bad_is_not_a_candidate() -> None:
    release = _rel()
    release["assets"] = [
        dict(release["assets"][0], digest="sha256:zz"),
        dict(release["assets"][0], browser_download_url=None),
    ]
    assert _pick([release]) is None


def test_trailing_z_timestamp_parses_as_utc() -> None:
    got = _pick([_rel(published_at="2026-11-20T09:00:00Z")])
    assert got is not None
    assert got.published_at == datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
