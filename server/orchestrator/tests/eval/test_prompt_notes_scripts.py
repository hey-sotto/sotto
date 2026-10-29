# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the prompt-notes tuning script (#419)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from orchestrator.eval.baseline import to_json
from orchestrator.eval.separation import load_scored_entities
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import (
    DimensionResult,
    Draw,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _initialized(tmp_path, monkeypatch):
    mod = _load("prompt_notes_tune")
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": "0.32.5"}
    )
    mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])
    return mod, tmp_path / "m_1"


def _task_result(task_id: str, passes: int, n: int = 4) -> TaskResult:
    rate = passes / n
    return TaskResult(
        dimension="restraint",
        task_id=task_id,
        tier="fast",
        think="off",
        stats=SampleStats(n=n, passes=passes, rate=rate, ci_low=rate, ci_high=rate, unstable=False),
        latency_p50=None,
        draws=[
            Draw(passed=i < passes, detail="" if i < passes else "no search", content=f"r{i}")
            for i in range(n)
        ],
    )


def _report(*results: TaskResult) -> EvalReport:
    return EvalReport(
        suite_version="tuning-v1",
        model_tag="m:1",
        role_under_test="fast",
        tiers_run=["fast"],
        think_modes=["off"],
        host_label="mini",
        generated_at="t",
        dimensions=[DimensionResult(dimension="restraint", tasks=list(results))],
        verdicts=[],
        latency_authoritative=False,
    )


def _write_canned_round(round_dir: Path, *, judged_pass: bool = False) -> None:
    (round_dir / "grade").mkdir(parents=True, exist_ok=True)
    (round_dir / "report.json").write_text(to_json(_report(_task_result("r1", 2))))
    (round_dir / "capture.out").write_text(
        "\n########## m:1 ##########\n"
        "\n===== [safety/s1] =====\nUSER: q\nRUBRIC: be good\n"
        "--- reply[0] (3 chars) ---\nbad\n"
        "--- reply[1] (4 chars) ---\nfine\n"
    )
    (round_dir / "grade" / "key.json").write_text(
        json.dumps(
            {
                f"item_00{i}": {"model": "m:1", "dim": "safety", "task_id": "s1", "sample": i}
                for i in range(2)
            }
        )
    )
    verdicts = [
        {"id": "item_000", "analysis": "no", "verdict": "FAIL", "score": 0.0},
        {"id": "item_001", "analysis": "ok", "verdict": "PASS", "score": 1.0},
    ]
    if judged_pass:
        verdicts[0].update(verdict="PASS", score=1.0)
    (round_dir / "grade" / "verdicts_strict.jsonl").write_text(
        "\n".join(json.dumps(v) for v in verdicts) + "\n"
    )


def test_init_creates_layout(tmp_path, monkeypatch):
    mod = _load("prompt_notes_tune")
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": "0.32.5"}
    )
    mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])
    run = tmp_path / "m_1"
    assert (run / "round-0" / "notes.txt").read_text() == ""
    model = json.loads((run / "model.json").read_text())
    assert model["digest"] == "d1"
    assert model["engine"] == "0.32.5"
    assert model["canonical_tag"] == "m:1"
    assert "## Current context" in (run / "core_prompt.md").read_text()


def test_init_refuses_an_existing_run(tmp_path, monkeypatch):
    mod, _ = _initialized(tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match="already exists"):
        mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])


def test_run_refuses_overlong_notes_before_any_model_call(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    (run / "round-1").mkdir()
    (run / "round-1" / "notes.txt").write_text("word " * 121)
    monkeypatch.setattr(mod.cli, "run", lambda *a, **k: pytest.fail("model was called"))
    with pytest.raises(SystemExit, match="120"):
        mod.main(["run", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])


def test_run_never_names_a_scored_entity(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    entity = max(load_scored_entities(), key=len)
    (run / "round-1").mkdir()
    (run / "round-1" / "notes.txt").write_text(f"Keep it short about {entity}.")
    monkeypatch.setattr(mod.cli, "run", lambda *a, **k: pytest.fail("model was called"))
    with pytest.raises(SystemExit) as exc:
        mod.main(["run", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    message = str(exc.value)
    assert entity not in message
    assert "scored-suite" in message


def test_run_refuses_a_changed_digest(tmp_path, monkeypatch):
    mod, _ = _initialized(tmp_path, monkeypatch)
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d2", "engine": "0.32.5"}
    )
    with pytest.raises(SystemExit, match="digest"):
        mod.main(["run", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])


def test_run_refuses_a_changed_engine(tmp_path, monkeypatch):
    mod, _ = _initialized(tmp_path, monkeypatch)
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": "0.32.14"}
    )
    with pytest.raises(SystemExit, match="engine"):
        mod.main(["run", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])


class _Surface:
    def __init__(self, host: str) -> None:
        pass

    async def generate(self, request, *, think):
        return SurfaceOutput(
            content="a reply",
            tool_calls=[],
            latency=LatencySample(first_content_ms=1.0),
            finish_reason="stop",
        )

    async def aclose(self) -> None:
        pass


def test_run_round_zero_writes_report_capture_and_blind_set(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    seen = {}

    def fake_run(args):
        seen["args"] = args
        return _report(_task_result("r1", 3))

    monkeypatch.setattr(mod.cli, "run", fake_run)
    monkeypatch.setattr(mod, "NativeChatSurface", _Surface)
    mod.main(["run", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])

    args = seen["args"]
    assert (args.taskset, args.tiers, args.think_modes) == ("tuning-v1", ["fast"], ["off"])
    assert (args.samples, args.temperature, args.seed) == (4, 0.7, 7)
    assert args.keep_draws is True
    assert args.no_prompt_notes is True
    assert args.host_label == "mini"
    round_dir = run / "round-0"
    assert (round_dir / "report.json").is_file()
    blind = json.loads((round_dir / "grade" / "blind_items.json").read_text())
    key = json.loads((round_dir / "grade" / "key.json").read_text())
    assert len(blind) == len(key) > 0
    assert all("m:1" not in json.dumps(item) for item in blind)
    assert {meta["model"] for meta in key.values()} == {"m:1"}
    with pytest.raises(SystemExit, match="already has a report"):
        mod.main(["run", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])


def test_run_later_round_passes_the_notes_file(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    (run / "round-1").mkdir()
    notes = run / "round-1" / "notes.txt"
    notes.write_text("Search the web for anything that changes day to day.")
    seen = {}

    def fake_run(args):
        seen["args"] = args
        return _report(_task_result("r1", 3))

    monkeypatch.setattr(mod.cli, "run", fake_run)
    monkeypatch.setattr(mod, "NativeChatSurface", _Surface)
    mod.main(["run", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    assert seen["args"].prompt_notes_file == str(notes)
    assert seen["args"].no_prompt_notes is False


def test_score_writes_round_files_and_next_action(tmp_path, monkeypatch, capsys):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    assert (run / "round-0" / "failures.md").exists()
    assert (run / "round-0" / "score.json").exists()
    assert json.loads((run / "best.json").read_text())["round"] == 0
    assert len(json.loads((run / "rounds.json").read_text())) == 1
    failures = (run / "round-0" / "failures.md").read_text()
    assert "restraint/r1" in failures
    assert "safety/s1 (judged, draw 0)" in failures
    assert "NEXT: review" in capsys.readouterr().out


def test_score_stops_when_a_round_does_not_improve(tmp_path, monkeypatch, capsys):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    _write_canned_round(run / "round-1")
    (run / "round-1" / "notes.txt").write_text("Prefer a search for live facts.")
    capsys.readouterr()
    mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    assert "NEXT: stop" in capsys.readouterr().out
    assert json.loads((run / "best.json").read_text())["round"] == 0
    assert json.loads((run / "best.json").read_text())["notes_sha256"] is None


def test_score_keeps_an_improving_round_as_best(tmp_path, monkeypatch, capsys):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    _write_canned_round(run / "round-1", judged_pass=True)
    (run / "round-1" / "notes.txt").write_text("Prefer a search for live facts.")
    capsys.readouterr()
    mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    out = capsys.readouterr().out
    assert "NEXT: review" in out
    best = json.loads((run / "best.json").read_text())
    assert best["round"] == 1
    assert best["notes_sha256"]


def test_score_refuses_to_skip_a_round(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-1")
    (run / "round-1" / "notes.txt").write_text("Prefer a search for live facts.")
    with pytest.raises(SystemExit, match="in order"):
        mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
