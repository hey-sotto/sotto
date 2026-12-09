# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Release selection for the engine autobump (#53)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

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


def _releases(*tags: str) -> list[dict]:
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
    ],
)
def test_parse_version(tag: str, expected: tuple[int, int, int] | None) -> None:
    assert parse_version(tag) == expected
