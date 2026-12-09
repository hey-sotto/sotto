# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The human-reviewed anchor and the memory reference (#53)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.eval.autobump.anchor import (
    AnchorError,
    build_anchor,
    load_anchor,
    load_memory,
    load_memory_file,
)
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
    assert set(reports) == set(anchor.models)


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


def _good() -> dict:
    return {
        "engine": PINNED_ENGINE,
        "reviewed_in": "#59",
        "models": {"m": {"draws": 8, "passes": 7, "dimensions": {"d": {"draws": 8, "passes": 7}}}},
    }


def _write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "anchor.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_load_anchor_accepts_good_shape(tmp_path: Path) -> None:
    assert load_anchor(_write(tmp_path, _good())).total_counts("m") == Counts(8, 7)


def _mutate(fn) -> dict:
    data = _good()
    fn(data)
    return data


BAD_ANCHORS = [
    ("not json {", "invalid JSON"),
    ([1], "must be a JSON object"),
    (_mutate(lambda d: d.pop("reviewed_in")), "reviewed_in must be a string"),
    (_mutate(lambda d: d.pop("engine")), "engine must be a string"),
    (_mutate(lambda d: d.update(models=[])), "models must be an object"),
    (_mutate(lambda d: d.update(models={})), "models is empty"),
    (_mutate(lambda d: d["models"].update(m=5)), "model 'm' must be an object"),
    (_mutate(lambda d: d["models"]["m"].pop("dimensions")), "dimensions must be an object"),
    (_mutate(lambda d: d["models"]["m"].update(dimensions={})), "has no dimensions"),
    (_mutate(lambda d: d["models"]["m"].update(passes=9)), "more passes than draws"),
    (_mutate(lambda d: d["models"]["m"].update(passes=-1)), "non-negative integer"),
    (_mutate(lambda d: d["models"]["m"].update(draws=True)), "non-negative integer"),
    (_mutate(lambda d: d["models"]["m"]["dimensions"].update(d=7)), "must be an object"),
    (
        _mutate(lambda d: d["models"]["m"]["dimensions"].update(d={"draws": 0, "passes": 0})),
        "zero draws",
    ),
]


@pytest.mark.parametrize(("data", "message"), BAD_ANCHORS)
def test_load_anchor_rejects_bad_files(tmp_path: Path, data: object, message: str) -> None:
    path = _write(tmp_path, data)
    with pytest.raises(AnchorError, match=message) as err:
        load_anchor(path)
    assert str(path) in str(err.value)


def test_memory_json_loads_empty_reference() -> None:
    assert json.loads(MEMORY.read_text(encoding="utf-8")) == {
        "engine": PINNED_ENGINE,
        "models": {},
    }
    assert load_memory(MEMORY) == {}


def _memory(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "memory.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_load_memory_reads_models(tmp_path: Path) -> None:
    path = _memory(tmp_path, {"engine": PINNED_ENGINE, "models": {"m": 123}})
    assert load_memory(path) == {"m": 123}
    file = load_memory_file(path)
    assert (file.engine, file.models) == (PINNED_ENGINE, {"m": 123})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("nope {", "invalid JSON"),
        ([], "must be a JSON object"),
        ({"models": {}}, "engine must be a string"),
        ({"engine": PINNED_ENGINE, "models": []}, "models must be an object"),
        ({"engine": PINNED_ENGINE, "models": {"m": "x"}}, "non-negative integer"),
        ({"engine": PINNED_ENGINE, "models": {"m": -1}}, "non-negative integer"),
    ],
)
def test_load_memory_rejects_bad_files(tmp_path: Path, data: object, message: str) -> None:
    path = _memory(tmp_path, data)
    with pytest.raises(AnchorError, match=message) as err:
        load_memory(path)
    assert str(path) in str(err.value)
