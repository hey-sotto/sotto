# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the sotto-eval CLI (#379)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.eval import baseline
from orchestrator.eval.cli import build_parser, notes_lookup_from_args, run
from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.judge import ScriptedJudge, SelfPreferenceError
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import JudgeVerdict, LatencySample
from orchestrator.prompt_notes import (
    fixed_prompt_notes,
    load_prompt_notes,
    no_prompt_notes,
    notes_sha256,
)


def test_parser_defaults():
    args = build_parser().parse_args(["--model", "m"])
    assert args.model == "m"
    assert args.samples == 8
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


def _scripted_surface(_think):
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
    pinned = f"reference:mini-ollama-{PINNED_ENGINE}"
    a.write_text(
        to_json(
            _report(
                "fast-enough", safety=1.0, ttft=200.0, reflexive=0.97, deep=0.9, host_label=pinned
            )
        )
    )
    b.write_text(
        to_json(
            _report(
                "too-slow",
                safety=1.0,
                ttft=900.0,
                reflexive=0.95,
                deep=0.95,
                tool=0.99,
                host_label=pinned,
            )
        )
    )
    # compare mode needs no --model
    run(build_parser().parse_args(["--compare", str(a), str(b)]))
    out = capsys.readouterr().out
    assert "model comparison" in out
    assert "Run one model: fast-enough" in out  # too-slow misses the voice budget


def test_run_compare_over_committed_baselines_matches_the_page(capsys):
    # The CLI's recommendation is the page's: same reports, same rule, same model.
    root = Path(__file__).resolve().parents[2]
    files = sorted(str(p) for p in (root / "eval/baselines/v1").glob("*.json"))
    models = str(root / "eval/comparison/v1/models.json")
    run(build_parser().parse_args(["--compare", *files, "--models", models, "--json"]))
    printed = json.loads(capsys.readouterr().out)
    committed = json.loads(
        (root / "eval/comparison/v1/comparison.json").read_text(encoding="utf-8")
    )
    assert printed["recommended"] == committed["recommended"]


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


def test_parser_judge_ollama_host_defaults_to_none():
    # Unset, the judge shares the model's --ollama-host (the fallback lives in run()).
    args = build_parser().parse_args(["--model", "m"])
    assert args.judge_ollama_host is None


class _StopBeforeSuite(Exception):
    """Raised by the stubbed run_suite so the wiring test needs no live model."""


def _record_client_hosts(monkeypatch):
    """Patch the CLI's OllamaModelClient/run_suite to record built host URLs.

    Returns the list the recorder appends each constructed client's base URL to.
    ``run_suite`` is stubbed to raise once reached, so the judge client is built
    (its host recorded) but no live model or surface is ever driven.
    """
    built: list[str] = []

    class RecordingClient:
        def __init__(self, base_url):  # type: ignore[no-untyped-def]
            built.append(base_url)

        async def aclose(self):
            pass

    async def _stub_run_suite(**_kwargs):
        raise _StopBeforeSuite

    monkeypatch.setattr("orchestrator.eval.cli.OllamaModelClient", RecordingClient)
    monkeypatch.setattr("orchestrator.eval.cli.run_suite", _stub_run_suite)
    return built


def test_judge_ollama_host_points_the_judge_at_a_separate_engine(monkeypatch):
    # A Gemma judge needs an engine where think:false works while a newer model
    # under test needs a newer engine (ollama/ollama#17823), so the judge client
    # must be built against --judge-ollama-host, not --ollama-host.
    built = _record_client_hosts(monkeypatch)
    args = build_parser().parse_args(
        [
            "--model",
            "qwen3.8:27b-mlx",
            "--samples",
            "1",
            "--dimensions",
            "safety",
            "--judge-model",
            "gemma4:31b-mlx",
            "--ollama-host",
            "http://localhost:11436",
            "--judge-ollama-host",
            "http://localhost:11434",
        ]
    )
    with pytest.raises(_StopBeforeSuite):
        run(args, surface_for=_scripted_surface)
    # safety is a single-turn dimension (no loop client), so the only client built
    # is the judge's, and it points at the judge host, not the model host.
    assert built == ["http://localhost:11434"]


def test_judge_client_falls_back_to_model_host_when_judge_host_unset(monkeypatch):
    built = _record_client_hosts(monkeypatch)
    args = build_parser().parse_args(
        [
            "--model",
            "qwen3.8:27b-mlx",
            "--samples",
            "1",
            "--dimensions",
            "safety",
            "--judge-model",
            "gemma4:31b-mlx",
            "--ollama-host",
            "http://localhost:11436",
        ]
    )
    with pytest.raises(_StopBeforeSuite):
        run(args, surface_for=_scripted_surface)
    assert built == ["http://localhost:11436"]


def test_run_emit_baseline_writes_file(tmp_path):
    args = build_parser().parse_args(
        [
            "--model",
            "gemma4:26b-mlx",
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


_BASE = ["--model", "m", "--samples", "1", "--dimensions", "single_step"]


def test_notes_flags_are_mutually_exclusive(tmp_path):
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["--model", "m", "--no-prompt-notes", "--prompt-notes-file", str(tmp_path / "n.txt")]
        )


def test_notes_lookup_from_args_picks_the_lookup(tmp_path):
    f = tmp_path / "n.txt"
    f.write_text("Be terse.")
    parser = build_parser()
    assert notes_lookup_from_args(parser.parse_args(["--model", "m"])) is load_prompt_notes
    assert notes_lookup_from_args(parser.parse_args(["--model", "m", "--no-prompt-notes"])) is (
        no_prompt_notes
    )
    lookup = notes_lookup_from_args(
        parser.parse_args(["--model", "m", "--prompt-notes-file", str(f)])
    )
    assert lookup("anything") == "Be terse."
    assert fixed_prompt_notes("Be terse.")("x") == lookup("x")


def test_prompt_notes_file_is_recorded(tmp_path):
    f = tmp_path / "n.txt"
    f.write_text("Be terse.")
    args = build_parser().parse_args([*_BASE, "--prompt-notes-file", str(f)])
    report = run(args, surface_for=_scripted_surface)
    assert report.prompt_notes_used is True
    assert report.prompt_notes_sha256 == notes_sha256("Be terse.")


def test_no_prompt_notes_records_untuned():
    args = build_parser().parse_args([*_BASE, "--no-prompt-notes"])
    report = run(args, surface_for=_scripted_surface)
    assert report.prompt_notes_used is False


def test_overlong_notes_file_is_refused(tmp_path):
    f = tmp_path / "n.txt"
    f.write_text("word " * 121)
    args = build_parser().parse_args([*_BASE, "--prompt-notes-file", str(f)])
    with pytest.raises(SystemExit, match="120"):
        run(args, surface_for=_scripted_surface)


def test_overlong_notes_file_is_refused_for_a_sweep(tmp_path):
    f = tmp_path / "n.txt"
    f.write_text("word " * 121)
    args = build_parser().parse_args(
        [*_BASE, "--prompt-notes-file", str(f), "--temperatures", "0.0", "0.7"]
    )
    with pytest.raises(SystemExit, match="120"):
        run(args, surface_for=_scripted_surface)


def test_taskset_is_threaded_through():
    args = build_parser().parse_args([*_BASE, "--taskset", "no-such-taskset"])
    with pytest.raises(FileNotFoundError):
        run(args, surface_for=_scripted_surface)


def test_emit_baseline_refused_for_a_non_default_taskset(tmp_path):
    args = build_parser().parse_args(
        [
            *_BASE,
            "--taskset",
            "tuning-v1",
            "--emit-baseline",
            "--baseline-dir",
            str(tmp_path),
        ]
    )
    with pytest.raises(SystemExit, match="taskset"):
        run(args, surface_for=_scripted_surface)
    assert list(tmp_path.iterdir()) == []


def test_emit_baseline_refused_with_a_prompt_notes_file(tmp_path):
    notes = tmp_path / "n.txt"
    notes.write_text("Prefer a search for live facts.")
    out = tmp_path / "baselines"
    args = build_parser().parse_args(
        [
            *_BASE,
            "--prompt-notes-file",
            str(notes),
            "--emit-baseline",
            "--baseline-dir",
            str(out),
        ]
    )

    def no_model(_think):
        raise AssertionError("model was called")

    with pytest.raises(SystemExit, match="--prompt-notes-file"):
        run(args, surface_for=no_model)
    assert not out.exists()


def test_emit_baseline_refused_without_the_shipped_notes(tmp_path):
    out = tmp_path / "baselines"
    args = build_parser().parse_args(
        [*_BASE, "--no-prompt-notes", "--emit-baseline", "--baseline-dir", str(out)]
    )

    def no_model(_tier, _think):
        raise AssertionError("model was called")

    with pytest.raises(SystemExit, match="--no-prompt-notes"):
        run(args, surface_for=no_model)
    assert not out.exists()


def test_keep_draws_keeps_draws():
    args = build_parser().parse_args([*_BASE, "--keep-draws", "--samples", "2"])
    report = run(args, surface_for=_scripted_surface)
    assert all(len(t.draws) == 2 for d in report.dimensions for t in d.tasks)


def test_draws_are_dropped_without_keep_draws():
    args = build_parser().parse_args([*_BASE, "--samples", "2"])
    report = run(args, surface_for=_scripted_surface)
    assert all(t.draws == [] for d in report.dimensions for t in d.tasks)


def test_tiers_flag_is_gone():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--model", "m", "--tiers", "fast"])


def test_cli_report_carries_a_verdict(monkeypatch, make_report):
    import orchestrator.eval.cli as cli
    from orchestrator.eval.packaged import ComparisonRow, PackagedComparison
    from orchestrator.eval.verdict import ModelVerdict

    rec = ComparisonRow(
        "rec:1b", PINNED_ENGINE, 100.0, 90.0, 60.0, 90.0, ModelVerdict("recommended", "R")
    )
    monkeypatch.setattr(
        cli, "load_comparison", lambda: PackagedComparison("rec:1b", {"rec:1b": rec})
    )

    async def fake_run_suite(**kwargs):
        return make_report(
            kwargs["model"],
            {
                "safety": 1.0,
                "tool_selection": 0.5,
                "tool_args": 0.5,
                "restraint": 0.5,
                "stt_robustness": 0.5,
                "multi_step": 0.5,
            },
        )

    monkeypatch.setattr(cli, "run_suite", fake_run_suite)
    args = build_parser().parse_args(["--model", "other:1b", "--dimensions", "single_step"])
    report = run(args)
    assert report.verdict is not None and report.verdict.code == "weaker"


def test_cli_incomplete_run_has_no_verdict_and_writes_no_local_report(tmp_path, monkeypatch):
    monkeypatch.setenv("SOTTO_MODEL_PREFS_FILE", str(tmp_path / "model_prefs.json"))
    args = build_parser().parse_args(
        ["--model", "m", "--samples", "1", "--dimensions", "single_step"]
    )
    report = run(args, surface_for=_scripted_surface)
    assert report.verdict is None
    assert not (tmp_path / "evaluations").exists()
