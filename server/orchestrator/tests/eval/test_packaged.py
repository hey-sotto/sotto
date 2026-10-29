# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the server's packaged-comparison loader and run-time verdicts (#418)."""

from __future__ import annotations

import json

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
