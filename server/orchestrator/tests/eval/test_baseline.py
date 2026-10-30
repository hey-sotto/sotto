# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import json

import pytest

from orchestrator.eval.baseline import (
    RECOMMENDED_MODELS,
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
    Verdict,
)


def test_recommended_models_cover_three_roles():
    roles = {m.role for m in RECOMMENDED_MODELS}
    assert roles == {"fast", "quality", "edge"}


def test_recommended_models_match_frozen_contract():
    by_role = {m.role: m for m in RECOMMENDED_MODELS}
    assert by_role["fast"].tag_env == "SOTTO_MODEL_FAST"
    assert by_role["fast"].default_tag == "gemma4:26b-mlx"
    assert by_role["quality"].tag_env == "SOTTO_MODEL_QUALITY"
    assert by_role["quality"].default_tag == "gemma4:31b-mlx"
    assert by_role["edge"].tag_env == "SOTTO_MODEL_EDGE"
    assert by_role["edge"].default_tag == "gemma4:e4b"


def test_sanitize_tag_makes_a_safe_filename():
    assert sanitize_tag("gemma4:26b-mlx") == "gemma4_26b-mlx"
    assert "/" not in sanitize_tag("ns/model:tag")
    assert ":" not in sanitize_tag("ns/model:tag")


def test_baseline_round_trips(tmp_path):
    r = EvalReport(
        suite_version=SUITE_VERSION,
        model_tag="gemma4:26b-mlx",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="reference:x",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[],
        verdicts=[],
        latency_authoritative=False,
    )
    blob = to_json(r)
    back = from_json(blob)
    assert back.model_tag == "gemma4:26b-mlx"
    assert back.latency_authoritative is False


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
        tier="fast",
        think="off",
        stats=stats,
        latency_p50=latency,
        draws=[],
    )
    dimension = DimensionResult(dimension="single_step", tasks=[task])
    verdict = Verdict(name="collapse_to_fast", fired=True, passed=True, rationale="close enough")
    report = EvalReport(
        suite_version=SUITE_VERSION,
        model_tag="gemma4:26b-mlx",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="reference:mac-mini-m4pro-48gb",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[dimension],
        verdicts=[verdict],
        latency_authoritative=False,
        notes=["generated for the baseline guard test"],
    )

    back = from_json(to_json(report))

    assert back == report


def test_from_json_tolerates_missing_draws_and_null_latency_p50():
    """A slightly-old or hand-authored baseline may omit optional fields.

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
        "tier": "fast",
        "think": "off",
        "stats": stats,
        "latency_p50": None,
        # "draws" intentionally omitted.
    }
    data = {
        "suite_version": SUITE_VERSION,
        "model_tag": "gemma4:26b-mlx",
        "role_under_test": "fast",
        "tiers_run": ["fast"],
        "think_modes": ["off"],
        "host_label": "reference:mac-mini-m4pro-48gb",
        "generated_at": "2026-08-13T00:00:00Z",
        "dimensions": [{"dimension": "single_step", "tasks": [task]}],
        "verdicts": [],
        "latency_authoritative": False,
    }

    report = from_json(json.dumps(data))

    assert report.dimensions[0].tasks[0].latency_p50 is None
    assert report.dimensions[0].tasks[0].draws == []


def test_from_json_raises_legible_error_on_missing_required_field():
    data = {
        "suite_version": SUITE_VERSION,
        "model_tag": "gemma4:26b-mlx",
        # "role_under_test" intentionally omitted (required).
        "tiers_run": ["fast"],
        "think_modes": ["off"],
        "host_label": "reference:x",
        "generated_at": "2026-08-13T00:00:00Z",
        "dimensions": [],
        "verdicts": [],
        "latency_authoritative": False,
    }

    with pytest.raises(ValueError, match="baseline missing field"):
        from_json(json.dumps(data))


def test_old_report_without_notes_fields_loads_as_untuned():
    blob = to_json(
        EvalReport(
            suite_version=SUITE_VERSION,
            model_tag="gemma4:26b-mlx",
            role_under_test="fast",
            tiers_run=["fast"],
            think_modes=["off"],
            host_label="local",
            generated_at="2026-08-13T00:00:00Z",
            dimensions=[],
            verdicts=[],
            latency_authoritative=True,
        )
    )
    data = json.loads(blob)
    del data["prompt_notes_used"]
    del data["prompt_notes_sha256"]
    back = from_json(json.dumps(data))
    assert back.prompt_notes_used is False
    assert back.prompt_notes_sha256 is None


def test_notes_fields_round_trip():
    report = EvalReport(
        suite_version=SUITE_VERSION,
        model_tag="gemma4:26b-mlx",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="local",
        generated_at="2026-08-13T00:00:00Z",
        dimensions=[],
        verdicts=[],
        latency_authoritative=True,
        prompt_notes_used=True,
        prompt_notes_sha256="ab" * 32,
    )
    assert from_json(to_json(report)) == report
