# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The human-reviewed anchor and the memory reference (#53)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.eval.autobump.anchor import build_anchor, load_anchor, load_memory
from orchestrator.eval.autobump.config import weekly_models
from orchestrator.eval.autobump.counts import Counts, report_counts
from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.pagegen.data import load_baselines

ORCH = Path(__file__).resolve().parents[3]
ANCHOR = ORCH / "eval" / "autobump" / "anchor.json"
MEMORY = ORCH / "eval" / "autobump" / "memory.json"
COMPARISON = ORCH / "eval" / "comparison" / "v1" / "comparison.json"
BASELINES = ORCH / "eval" / "baselines" / "v1"


def _on_pin_reports() -> dict:
    comparison = json.loads(COMPARISON.read_text(encoding="utf-8"))
    tags = set(weekly_models(comparison))
    return {r.model_tag: r for r in load_baselines(BASELINES) if r.model_tag in tags}


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


def test_anchor_covers_every_on_pin_baseline() -> None:
    anchor = load_anchor(ANCHOR)
    reports = _on_pin_reports()
    assert reports
    assert set(reports) <= set(anchor.models)


def test_anchor_engine_not_older_than_oldest_on_pin_baseline() -> None:
    comparison = json.loads(COMPARISON.read_text(encoding="utf-8"))
    pin = comparison["pinned_engine"]
    tags = set(weekly_models(comparison))
    oldest = min(
        (r["engine_version"] for r in comparison["rows"] if r["model_tag"] in tags),
        key=_version,
    )
    assert pin == PINNED_ENGINE
    assert _version(load_anchor(ANCHOR).engine) >= _version(oldest)


def test_build_anchor_roundtrip(tmp_path: Path) -> None:
    reports = _on_pin_reports()
    data = build_anchor(reports, engine=PINNED_ENGINE, reviewed_in="#59")
    path = tmp_path / "anchor.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    anchor = load_anchor(path)
    assert (anchor.engine, anchor.reviewed_in) == (PINNED_ENGINE, "#59")
    for tag, report in reports.items():
        total, dims = report_counts(report)
        assert anchor.total_counts(tag) == total
        assert anchor.dimension_counts(tag) == dims
    assert anchor.total_counts("absent:model") is None
    assert anchor.dimension_counts("absent:model") is None


def test_anchor_counts_equal_committed_baselines() -> None:
    anchor = load_anchor(ANCHOR)
    for tag, report in _on_pin_reports().items():
        total, dims = report_counts(report)
        assert anchor.total_counts(tag) == total
        assert anchor.dimension_counts(tag) == dims
        assert all(isinstance(c, Counts) and c.draws > 0 for c in dims.values())


def test_load_anchor_rejects_malformed(tmp_path: Path) -> None:
    path = tmp_path / "anchor.json"
    path.write_text(json.dumps({"engine": PINNED_ENGINE, "models": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="reviewed_in"):
        load_anchor(path)


def test_memory_json_loads_empty_reference() -> None:
    assert json.loads(MEMORY.read_text(encoding="utf-8")) == {
        "engine": PINNED_ENGINE,
        "models": {},
    }
    assert load_memory(MEMORY) == {}


def test_load_memory_reads_models(tmp_path: Path) -> None:
    path = tmp_path / "memory.json"
    path.write_text(json.dumps({"engine": "1.0.0", "models": {"m": 123}}), encoding="utf-8")
    assert load_memory(path) == {"m": 123}
    path.write_text(json.dumps({"engine": "1.0.0", "models": {"m": "x"}}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_memory(path)
