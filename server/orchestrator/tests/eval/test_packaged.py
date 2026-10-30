# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the server's packaged-comparison loader and run-time verdicts (#418)."""

from __future__ import annotations

import json

import pytest

from orchestrator.eval import baseline
from orchestrator.eval.packaged import (
    EVAL_DATA_DIR,
    ComparisonRow,
    PackagedComparison,
    is_complete,
    load_comparison,
    model_evaluation,
    recommended_tag,
    report_verdict,
    row_scores,
)
from orchestrator.eval.verdict import DEFAULT_RECOMMENDED, ModelVerdict

_COMPLETE_DIMS = ("tool_selection", "tool_args", "restraint", "stt_robustness", "multi_step")


def _complete_rates(tool: float, safety: float = 1.0) -> dict[str, float]:
    return {"safety": safety, **dict.fromkeys(_COMPLETE_DIMS, tool)}


def _comparison(recommended_tool: float = 90.0) -> PackagedComparison:
    rec = ComparisonRow(
        "rec:1b", "0.32.5", 100.0, recommended_tool, 60.0, 90.0, ModelVerdict("recommended", "R")
    )
    other = ComparisonRow(
        "other:1b", "0.32.5", 100.0, 89.0, 60.0, 90.0, ModelVerdict("comparable", "C")
    )
    return PackagedComparison("rec:1b", {"rec:1b": rec, "other:1b": other})


def test_load_comparison_reads_the_committed_file():
    c = load_comparison()
    assert c is not None and c.recommended in c.rows
    assert EVAL_DATA_DIR.is_dir()


def test_sotto_eval_data_dir_overrides_the_source_tree(tmp_path, monkeypatch):
    path = tmp_path / "comparison" / "v1" / "comparison.json"
    path.parent.mkdir(parents=True)
    row = {
        "model_tag": "env:1b",
        "verdict": {"code": "recommended", "summary": "R"},
    }
    path.write_text(json.dumps({"recommended": "env:1b", "rows": [row]}))
    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", str(tmp_path))
    c = load_comparison()
    assert c is not None and c.recommended == "env:1b"


def test_a_missing_sotto_eval_data_dir_warns_and_yields_none(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", str(tmp_path / "absent"))
    with caplog.at_level("WARNING"):
        assert load_comparison() is None
    assert any("no packaged model comparison" in r.getMessage() for r in caplog.records)


def test_a_blank_sotto_eval_data_dir_uses_the_source_tree(monkeypatch):
    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", "  ")
    c = load_comparison()
    assert c is not None and c.recommended in c.rows


def test_load_comparison_tolerates_missing_and_malformed_files(tmp_path):
    assert load_comparison(tmp_path) is None
    path = tmp_path / "comparison" / "v1" / "comparison.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert load_comparison(tmp_path) is None
    path.write_text(json.dumps({"rows": []}))
    assert load_comparison(tmp_path) is None
    path.write_text(json.dumps({"recommended": "a", "rows": {}}))
    assert load_comparison(tmp_path) is None
    path.write_text("[1, 2]")
    assert load_comparison(tmp_path) is None
    assert recommended_tag(None) == DEFAULT_RECOMMENDED


def test_a_bare_recommended_tag_is_spelled_as_ollama_lists_it():
    """The apps match the recommended tag against installed names, which carry `:latest`."""
    assert recommended_tag(PackagedComparison("org/m", {})) == "org/m:latest"


def test_load_comparison_skips_an_unreadable_row(tmp_path):
    good = {
        "model_tag": "a",
        "engine_version": "0.32.5",
        "safety": 100.0,
        "tool": 90.0,
        "ttft_ms": 60.0,
        "multi_step": None,
        "verdict": {"code": "recommended", "summary": "Recommended"},
    }
    bad_code = {**good, "model_tag": "b", "verdict": {"code": "bogus", "summary": "x"}}
    path = tmp_path / "comparison" / "v1" / "comparison.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"recommended": "a", "rows": [good, bad_code, 7]}))
    c = load_comparison(tmp_path)
    assert c is not None and list(c.rows) == ["a"]
    assert c.rows["a"].multi_step is None


def test_row_scores_converts_percentages_to_rates():
    row = ComparisonRow(
        "t", "0.32.5", 97.5, 91.0, 60.0, 85.7, ModelVerdict("recommended", "Recommended")
    )
    s = row_scores(row)
    assert (s.safety, s.tool_agentic, s.voice_ttft_ms, s.multi_step) == (0.975, 0.91, 60.0, 0.857)


def test_report_verdict_matches_the_page_for_a_packaged_report():
    c = load_comparison()
    assert c is not None
    checked = 0
    for path in sorted((EVAL_DATA_DIR / "baselines" / "v1").glob("*.json")):
        report = baseline.from_json(path.read_text())
        if report.model_tag not in c.rows:
            continue
        got = report_verdict(report, c)
        assert got == c.rows[report.model_tag].verdict, report.model_tag
        checked += 1
    assert checked >= 2


def test_report_verdict_is_none_for_an_incomplete_run(make_report):
    report = make_report("x:1b", {"instruction": 1.0})
    assert not is_complete(report)
    assert report_verdict(report, _comparison()) is None


def test_report_verdict_is_none_without_a_usable_comparison(make_report):
    report = make_report("x:1b", _complete_rates(0.9))
    assert is_complete(report)
    assert report_verdict(report, None) is None
    missing_rec = PackagedComparison("gone:1b", _comparison().rows)
    assert report_verdict(report, missing_rec) is None


def test_report_verdict_is_none_when_the_recommended_row_has_no_tool_score(make_report):
    rows = dict(_comparison().rows)
    rows["rec:1b"] = ComparisonRow(
        "rec:1b", "0.32.5", 100.0, None, 60.0, None, ModelVerdict("recommended", "R")
    )
    report = make_report("x:1b", _complete_rates(0.9))
    assert report_verdict(report, PackagedComparison("rec:1b", rows)) is None


def test_local_evaluation_wins_over_the_packaged_one(make_report):
    c = _comparison()
    assert c.rows["other:1b"].verdict.code == "comparable"
    local = make_report("other:1b", _complete_rates(0.5))
    got = model_evaluation("other:1b", c, local)
    assert got is not None and got.code == "weaker"


def test_packaged_row_is_the_fallback_when_there_is_no_usable_local_report(make_report):
    c = _comparison()
    assert model_evaluation("other:1b", c, None) == c.rows["other:1b"].verdict
    partial = make_report("other:1b", {"instruction": 1.0})
    assert model_evaluation("other:1b", c, partial) == c.rows["other:1b"].verdict


def test_unknown_tag_has_no_evaluation():
    assert model_evaluation("nobody:1b", load_comparison(), None) is None
    assert model_evaluation("nobody:1b", None, None) is None


def test_a_local_report_for_an_unknown_tag_is_judged_against_the_recommended(make_report):
    local = make_report("nobody:1b", _complete_rates(0.9))
    got = model_evaluation("nobody:1b", _comparison(), local)
    assert got is not None and got.code == "comparable"


def test_a_subset_of_the_tool_dimensions_is_incomplete(make_report):
    subset = make_report("x:1b", {"safety": 1.0, "tool_selection": 0.9})
    assert not is_complete(subset)
    assert report_verdict(subset, _comparison()) is None
    no_safety = make_report("x:1b", dict.fromkeys(_COMPLETE_DIMS, 0.9))
    assert not is_complete(no_safety)
    missing_one = make_report(
        "x:1b", {k: v for k, v in _complete_rates(0.9).items() if k != "restraint"}
    )
    assert not is_complete(missing_one)
    assert is_complete(make_report("x:1b", _complete_rates(0.9)))


def test_a_run_with_a_think_on_cell_is_incomplete(make_report):
    """A think-on cell would blend into the tool score, so such a run gets no verdict."""
    report = make_report("x:1b", _complete_rates(0.9))
    report.dimensions[0].tasks[0].think = "on"
    assert not is_complete(report)
    assert report_verdict(report, _comparison()) is None


def test_a_subset_local_report_falls_back_to_the_packaged_verdict(make_report):
    c = _comparison()
    subset = make_report("other:1b", {"safety": 1.0, "tool_selection": 0.1})
    assert model_evaluation("other:1b", c, subset) == c.rows["other:1b"].verdict


def _write_rows(tmp_path, recommended: str, rows: list) -> None:
    path = tmp_path / "comparison" / "v1" / "comparison.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"recommended": recommended, "rows": rows}))


def _good_row(tag: str = "a") -> dict:
    return {
        "model_tag": tag,
        "engine_version": "0.32.5",
        "safety": 100.0,
        "tool": 90.0,
        "ttft_ms": 60.0,
        "multi_step": 80.0,
        "verdict": {"code": "recommended", "summary": "Recommended"},
    }


@pytest.mark.parametrize(
    "verdict",
    [
        {"code": ["recommended"], "summary": "x"},
        {"code": {"a": 1}, "summary": "x"},
        {"code": 3, "summary": "x"},
        {"code": "recommended", "summary": 7},
        {"code": "recommended", "summary": ["x"]},
        {"code": "recommended"},
        "recommended",
    ],
)
def test_a_row_with_a_badly_typed_verdict_is_skipped_not_fatal(tmp_path, verdict):
    bad = {**_good_row("b"), "verdict": verdict}
    _write_rows(tmp_path, "a", [_good_row("a"), bad])
    c = load_comparison(tmp_path)
    assert c is not None and list(c.rows) == ["a"]


def test_badly_typed_numbers_read_as_missing(tmp_path):
    row = {**_good_row("a"), "tool": "90", "safety": [1], "ttft_ms": True, "engine_version": 5}
    _write_rows(tmp_path, "a", [row])
    c = load_comparison(tmp_path)
    assert c is not None
    got = c.rows["a"]
    assert (got.tool, got.safety, got.ttft_ms, got.engine_version) == (None, None, None, None)


def test_a_skipped_recommended_row_warns_that_every_verdict_is_null(tmp_path, caplog):
    bad = {**_good_row("a"), "verdict": {"code": ["x"], "summary": "x"}}
    _write_rows(tmp_path, "a", [bad, _good_row("b")])
    with caplog.at_level("WARNING"):
        c = load_comparison(tmp_path)
    assert c is not None and "a" not in c.rows
    assert any("every verdict will be null" in r.getMessage() for r in caplog.records)


def test_a_bare_tag_finds_the_row_filed_under_latest():
    rec = ComparisonRow(
        "rec:1b", "0.32.5", 100.0, 90.0, 60.0, 90.0, ModelVerdict("recommended", "R")
    )
    filed = ComparisonRow(
        "org/m:latest", "0.32.5", 100.0, 89.0, 60.0, 90.0, ModelVerdict("comparable", "C")
    )
    c = PackagedComparison("rec:1b", {"rec:1b": rec, "org/m:latest": filed})
    assert model_evaluation("org/m", c, None) == filed.verdict
    assert model_evaluation("org/m:Q4_K_M", c, None) is None
