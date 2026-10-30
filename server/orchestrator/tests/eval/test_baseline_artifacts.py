# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard for the committed packaged baselines under eval/baselines/<SUITE_VERSION>/.

These JSON files are generated on the reference host (docs/benchmarks/model-tiers.md,
"Sotto Evaluation baselines") and committed, not gitignored. This test loads
whatever is committed and checks it is self-consistent: every file parses in the
current report shape, every comparison row has a packaged baseline, and each
baseline carries the verdict its comparison row gives it.
"""

import json
from pathlib import Path

import pytest

from orchestrator.eval.baseline import SUITE_VERSION, from_json, sanitize_tag
from orchestrator.eval.verdict import ModelVerdict

_EVAL = Path(__file__).resolve().parents[2] / "eval"
BASE = _EVAL / "baselines" / SUITE_VERSION
COMPARISON = _EVAL / "comparison" / SUITE_VERSION / "comparison.json"
UNTUNED = _EVAL / "comparison" / SUITE_VERSION / "untuned"


def _baseline_files() -> list[Path]:
    files = sorted(BASE.glob("*.json")) if BASE.exists() else []
    if not files:
        pytest.skip("no committed baselines yet (generated on the reference host)")
    return files


def _load(path: Path):  # type: ignore[no-untyped-def]
    """Parse one committed report, naming the file when it is in an old shape."""
    try:
        return from_json(path.read_text())
    except KeyError as exc:
        pytest.fail(f"{path.name} is not in the current report shape ({exc}); convert it")


def test_committed_baselines_load_and_are_reference_latency():
    for f in _baseline_files():
        r = _load(f)
        assert r.suite_version == SUITE_VERSION
        assert r.latency_authoritative is False  # a packaged baseline is a reference figure
        assert r.model_tag


def test_committed_baselines_carry_a_verdict_key():
    for f in _baseline_files():
        assert "verdict" in json.loads(f.read_text()), f.name
        _load(f)


def test_every_comparison_row_has_a_packaged_baseline():
    rows = json.loads(COMPARISON.read_text())["rows"]
    for row in rows:
        assert (BASE / f"{sanitize_tag(row['model_tag'])}.json").exists(), row["model_tag"]


def test_baseline_verdicts_match_the_comparison_rows():
    rows = {row["model_tag"]: row for row in json.loads(COMPARISON.read_text())["rows"]}
    for f in _baseline_files():
        report = _load(f)
        row = rows.get(report.model_tag)
        if row is None:
            continue
        assert report.verdict == ModelVerdict(**row["verdict"]), f.name


def test_untuned_reports_carry_no_verdict():
    files = sorted(UNTUNED.glob("*.json")) if UNTUNED.exists() else []
    for f in files:
        assert _load(f).verdict is None, f.name
