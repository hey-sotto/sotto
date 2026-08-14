# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the sotto-eval CLI (#379)."""

from __future__ import annotations

import json

import pytest

from orchestrator.eval.cli import build_parser, run
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import LatencySample


def test_parser_defaults():
    args = build_parser().parse_args(["--model", "m"])
    assert args.model == "m"
    assert args.samples == 8
    assert args.tiers == ["fast", "quality"]
    assert args.temperature == 0.0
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
