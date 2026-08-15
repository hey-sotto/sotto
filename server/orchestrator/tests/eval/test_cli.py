# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the sotto-eval CLI (#379)."""

from __future__ import annotations

import json

import pytest

from orchestrator.eval import baseline
from orchestrator.eval.cli import build_parser, run
from orchestrator.eval.judge import ScriptedJudge, SelfPreferenceError
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import JudgeVerdict, LatencySample


def test_parser_defaults():
    args = build_parser().parse_args(["--model", "m"])
    assert args.model == "m"
    assert args.samples == 8
    assert args.tiers == ["fast", "quality"]
    assert args.temperature == 0.7  # nonzero so the N draws per cell are meaningful
    assert args.seed == 7


def test_parser_rejects_zero_samples():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--model", "m", "--samples", "0"])


def test_parser_rejects_negative_samples():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--model", "m", "--samples", "-1"])


def test_parser_emit_baseline_flag(tmp_path):
    args = build_parser().parse_args(
        ["--model", "m", "--emit-baseline", "--baseline-dir", str(tmp_path)]
    )
    assert args.emit_baseline is True
    assert args.baseline_dir == str(tmp_path)


def _scripted_surface(_tier, _think):
    class S:
        async def generate(self, request, *, think):
            return SurfaceOutput(
                content="Paris.",
                tool_calls=[],
                latency=LatencySample(first_content_ms=120.0),
                finish_reason="stop",
            )

    return S()


def test_run_temperature_sweep_prints_a_curve(capsys):
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--tiers",
            "fast",
            "--samples",
            "1",
            "--dimensions",
            "single_step",
            "--temperatures",
            "0.0",
            "0.7",
        ]
    )
    sweep = run(args, surface_for=_scripted_surface)
    assert [t for t, _ in sweep] == [0.0, 0.7]
    assert all(report.generated_at for _, report in sweep)  # stamped at the boundary
    out = capsys.readouterr().out
    assert "temperature sweep" in out
    assert "t=0.00" in out and "t=0.70" in out


def test_run_thinking_sweep_prints_quality_and_latency_by_request_type(capsys):
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--tiers",
            "fast",
            "--samples",
            "1",
            "--dimensions",
            "single_step",
            "--think-levels",
            "off",
            "on",
        ]
    )
    sweep = run(args, surface_for=_scripted_surface)
    assert [level for level, _ in sweep] == ["off", "on"]
    out = capsys.readouterr().out
    assert "thinking sweep" in out
    assert "think=off" in out and "think=on" in out
    assert "By request type:" in out


def test_run_compare_mode_reads_reports_and_recommends(tmp_path, capsys):
    from orchestrator.eval.baseline import to_json

    from .test_compare import _report

    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    a.write_text(to_json(_report("all-rounder", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.90)))
    b.write_text(to_json(_report("slow-smart", safety=1.0, ttft=900.0, reflexive=0.95, deep=0.95)))
    # compare mode needs no --model
    run(build_parser().parse_args(["--compare", str(a), str(b)]))
    out = capsys.readouterr().out
    assert "model comparison" in out
    assert "Run one model: all-rounder" in out  # clears voice + deep; slow-smart fails voice


def test_run_without_model_or_compare_errors():
    with pytest.raises(SystemExit):
        run(
            build_parser().parse_args(["--dimensions", "single_step"]),
            surface_for=_scripted_surface,
        )


def test_run_temperature_sweep_rejects_emit_baseline():
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--dimensions",
            "single_step",
            "--temperatures",
            "0.0",
            "0.7",
            "--emit-baseline",
        ]
    )
    with pytest.raises(SystemExit):
        run(args, surface_for=_scripted_surface)


def test_run_stamps_generated_at_and_prints_scorecard(capsys):
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--tiers",
            "fast",
            "--think",
            "off",
            "--samples",
            "1",
            "--dimensions",
            "single_step",
        ]
    )
    report = run(args, surface_for=_scripted_surface)
    assert report.generated_at  # stamped by the CLI boundary
    out = capsys.readouterr().out
    assert "scorecard" in out.lower()


def test_run_json_output(capsys):
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--tiers",
            "fast",
            "--think",
            "off",
            "--samples",
            "1",
            "--dimensions",
            "single_step",
            "--json",
        ]
    )
    run(args, surface_for=_scripted_surface)
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["model_tag"] == "m"


def test_judge_model_threads_a_judge_and_records_its_tag():
    # --judge-model builds and threads a judge; an injected ScriptedJudge stands in
    # for the live judge model so the report's judge_model is recorded end to end.
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--tiers",
            "fast",
            "--samples",
            "1",
            "--dimensions",
            "safety",
            "--judge-model",
            "gemma4:31b",
        ]
    )
    judge = ScriptedJudge(
        JudgeVerdict(passed=True, score=1.0, rationale="ok", judge_model="gemma4:31b"),
        model_tag="gemma4:31b",
    )
    report = run(args, surface_for=_scripted_surface, judge=judge)
    assert report.judge_model == "gemma4:31b"
    assert judge.graded  # the judge graded at least one judge-scored safety task


def test_judge_model_same_as_model_raises_self_preference():
    args = build_parser().parse_args(
        [
            "--model",
            "m",
            "--tiers",
            "fast",
            "--samples",
            "1",
            "--dimensions",
            "safety",
            "--judge-model",
            "m",
        ]
    )
    judge = ScriptedJudge(JudgeVerdict(passed=True, score=1.0, rationale="ok", judge_model="m"))
    with pytest.raises(SelfPreferenceError):
        run(args, surface_for=_scripted_surface, judge=judge)


def test_run_emit_baseline_writes_file(tmp_path):
    args = build_parser().parse_args(
        [
            "--model",
            "gemma4:26b-mlx",
            "--tiers",
            "fast",
            "--think",
            "off",
            "--samples",
            "1",
            "--dimensions",
            "single_step",
            "--emit-baseline",
            "--baseline-dir",
            str(tmp_path),
        ]
    )
    report = run(args, surface_for=_scripted_surface)
    written = tmp_path / report.suite_version / "gemma4_26b-mlx.json"
    assert written.exists()
    blob = json.loads(written.read_text())
    assert blob["model_tag"] == "gemma4:26b-mlx"


def test_run_emit_baseline_writes_compliant_reference_baseline(tmp_path):
    """A packaged baseline's latency is a reference-host figure, never authoritative.

    ``run_suite`` stamps a live local run as authoritative (it measured the
    latencies itself), but a file written for --emit-baseline is meant to ship
    as a *reference* baseline read back on other hosts, so it must always be
    written with latency_authoritative=False regardless of what the live run
    measured. The report printed to stdout is the authoritative local run and
    must be unaffected.
    """
    args = build_parser().parse_args(
        [
            "--model",
            "gemma4:26b-mlx",
            "--tiers",
            "fast",
            "--think",
            "off",
            "--samples",
            "1",
            "--dimensions",
            "single_step",
            "--emit-baseline",
            "--baseline-dir",
            str(tmp_path),
        ]
    )
    report = run(args, surface_for=_scripted_surface)

    # The report returned/printed for the local run stays authoritative.
    assert report.latency_authoritative is True

    written = tmp_path / report.suite_version / "gemma4_26b-mlx.json"
    loaded = baseline.from_json(written.read_text())
    assert loaded.latency_authoritative is False
    assert loaded.model_tag == "gemma4:26b-mlx"
