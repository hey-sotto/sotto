# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import json

import pytest

from orchestrator.eval.baseline import (
    SUITE_VERSION,
    from_json,
    sanitize_tag,
    to_json,
)
from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)
from orchestrator.eval.verdict import SUMMARIES, ModelVerdict


def _report(**overrides) -> EvalReport:
    fields = {
        "suite_version": SUITE_VERSION,
        "model_tag": "gemma4:26b-mlx",
        "think_modes": ["off"],
        "host_label": "reference:x",
        "generated_at": "2026-08-13T00:00:00Z",
        "dimensions": [],
        "latency_authoritative": False,
    }
    fields.update(overrides)
    return EvalReport(**fields)


def test_sanitize_tag_makes_a_safe_filename():
    assert sanitize_tag("gemma4:26b-mlx") == "gemma4_26b-mlx"
    assert "/" not in sanitize_tag("ns/model:tag")
    assert ":" not in sanitize_tag("ns/model:tag")


def test_baseline_round_trips(tmp_path):
    back = from_json(to_json(_report()))
    assert back.model_tag == "gemma4:26b-mlx"
    assert back.latency_authoritative is False
    assert back.verdict is None


def test_round_trip_keeps_the_verdict():
    report = _report(verdict=ModelVerdict("comparable", SUMMARIES["comparable"]))
    assert from_json(to_json(report)).verdict == report.verdict


def test_to_json_writes_the_verdict_object():
    report = _report(verdict=ModelVerdict("weaker", SUMMARIES["weaker"]))
    data = json.loads(to_json(report))
    assert data["verdict"] == {"code": "weaker", "summary": SUMMARIES["weaker"]}
    assert {"role_under_test", "tiers_run", "verdicts"}.isdisjoint(data)


def test_from_json_rejects_the_old_shape():
    old = json.loads(to_json(_report()))
    old["tiers_run"] = ["fast"]
    del old["verdict"]
    with pytest.raises(KeyError):
        from_json(json.dumps(old))


def test_baseline_round_trips_populated_report():
    stats = SampleStats(n=5, passes=4, rate=0.8, ci_low=0.4, ci_high=0.97, unstable=False)
    latency = LatencySample(
        first_token_ms=12.5,
        first_content_ms=13.0,
        reasoning_onset_ms=None,
        first_closed_sentence_ms=400.0,
        first_tool_call_ms=None,
        total_wall_ms=1200.0,
        tokens_per_sec=42.0,
    )
    task = TaskResult(
        dimension="single_step",
        task_id="greet",
        think="off",
        stats=stats,
        latency_p50=latency,
        draws=[],
    )
    dimension = DimensionResult(dimension="single_step", tasks=[task])
    report = _report(
        host_label="reference:mac-mini-m4pro-48gb",
        dimensions=[dimension],
        verdict=ModelVerdict("recommended", SUMMARIES["recommended"]),
        notes=["generated for the baseline guard test"],
    )

    back = from_json(to_json(report))

    assert back == report


def test_from_json_tolerates_missing_draws_and_null_latency_p50():
    """A hand-authored baseline may omit optional fields.

    ``draws`` is not present on every task result (a packaged baseline can
    reasonably omit the raw per-draw detail), and ``latency_p50`` may be
    explicitly null (a dimension with no latency scorer). Neither should raise
    a bare KeyError; from_json should rebuild the report with the field
    defaulted / left None.
    """
    stats = {"n": 5, "passes": 4, "rate": 0.8, "ci_low": 0.4, "ci_high": 0.97, "unstable": False}
    task = {
        "dimension": "single_step",
        "task_id": "greet",
        "think": "off",
        "stats": stats,
        "latency_p50": None,
        # "draws" intentionally omitted.
    }
    data = {
        "suite_version": SUITE_VERSION,
        "model_tag": "gemma4:26b-mlx",
        "think_modes": ["off"],
        "host_label": "reference:mac-mini-m4pro-48gb",
        "generated_at": "2026-08-13T00:00:00Z",
        "dimensions": [{"dimension": "single_step", "tasks": [task]}],
        "latency_authoritative": False,
        "verdict": None,
    }

    report = from_json(json.dumps(data))

    assert report.dimensions[0].tasks[0].latency_p50 is None
    assert report.dimensions[0].tasks[0].draws == []
    assert report.verdict is None


def test_from_json_raises_legible_error_on_missing_required_field():
    data = json.loads(to_json(_report()))
    del data["think_modes"]

    with pytest.raises(KeyError) as info:
        from_json(json.dumps(data))
    assert str(info.value) == "baseline missing field: think_modes"


@pytest.mark.parametrize(
    "bad", [{"code": "weaker"}, {"code": "weaker", "summary": "s", "x": 1}, "weaker"]
)
def test_from_json_refuses_a_malformed_verdict_legibly(bad):
    data = json.loads(to_json(_report()))
    data["verdict"] = bad

    with pytest.raises(KeyError) as info:
        from_json(json.dumps(data))
    assert str(info.value).startswith("baseline verdict must be null or an object")


def test_report_without_notes_fields_loads_as_untuned():
    data = json.loads(to_json(_report(latency_authoritative=True)))
    del data["prompt_notes_used"]
    del data["prompt_notes_sha256"]
    back = from_json(json.dumps(data))
    assert back.prompt_notes_used is False
    assert back.prompt_notes_sha256 is None


def test_notes_fields_round_trip():
    report = _report(
        latency_authoritative=True,
        prompt_notes_used=True,
        prompt_notes_sha256="ab" * 32,
    )
    assert from_json(to_json(report)) == report
