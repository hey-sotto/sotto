# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the prompt-notes tuning script (#419)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
from pathlib import Path

import pytest

from orchestrator.eval.baseline import to_json
from orchestrator.eval.comparison_build import PINNED_ENGINE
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
from orchestrator.prompt_notes import notes_sha256

from .test_acceptance import NOTES, TUNED_LABEL, UNTUNED_LABEL, _pair

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _initialized(tmp_path, monkeypatch):
    mod = _load("prompt_notes_tune")
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": mod.PINNED_ENGINE}
    )
    mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])
    return mod, tmp_path / "m_1"


def _task_result(task_id: str, passes: int, n: int = 4) -> TaskResult:
    rate = passes / n
    return TaskResult(
        dimension="restraint",
        task_id=task_id,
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
        think_modes=["off"],
        host_label="mini",
        generated_at="t",
        dimensions=[DimensionResult(dimension="restraint", tasks=list(results))],
        latency_authoritative=False,
    )


def _write_canned_round(
    round_dir: Path, *, judged_pass: bool = False, notes: str | None = None
) -> None:
    (round_dir / "grade").mkdir(parents=True, exist_ok=True)
    report = _report(_task_result("r1", 2))
    if notes is not None:
        (round_dir / "notes.txt").write_text(notes)
        report.prompt_notes_used = True
        report.prompt_notes_sha256 = notes_sha256(notes)
    (round_dir / "report.json").write_text(to_json(report))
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
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": mod.PINNED_ENGINE}
    )
    mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])
    run = tmp_path / "m_1"
    assert (run / "round-0" / "notes.txt").read_text() == ""
    model = json.loads((run / "model.json").read_text())
    assert model["digest"] == "d1"
    assert model["engine"] == mod.PINNED_ENGINE
    assert model["canonical_tag"] == "m:1"
    assert "## Current context" in (run / "core_prompt.md").read_text()


def test_script_pin_matches_the_comparison_pin():
    """The script keeps its own pin copy; a bump must move both (#53)."""
    assert _load("prompt_notes_tune").PINNED_ENGINE == PINNED_ENGINE


def test_init_refuses_an_unpinned_engine(tmp_path, monkeypatch):
    mod = _load("prompt_notes_tune")
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": "0.32.14"}
    )
    with pytest.raises(SystemExit, match=re.escape(mod.PINNED_ENGINE)):
        mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])
    assert not (tmp_path / "m_1").exists()
    with pytest.raises(SystemExit, match=re.escape(mod.PINNED_ENGINE)):
        mod.main(
            ["init", "--model", "m:1", "--runs-root", str(tmp_path), "--allow-engine", "0.33.0"]
        )


def test_init_accepts_an_explicitly_allowed_engine(tmp_path, monkeypatch):
    mod = _load("prompt_notes_tune")
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": "0.32.14"}
    )
    mod.main(["init", "--model", "m:1", "--runs-root", str(tmp_path), "--allow-engine", "0.32.14"])
    assert json.loads((tmp_path / "m_1" / "model.json").read_text())["engine"] == "0.32.14"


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
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d2", "engine": mod.PINNED_ENGINE}
    )
    monkeypatch.setattr(mod.cli, "run", lambda *a, **k: pytest.fail("model was called"))
    with pytest.raises(SystemExit, match="digest"):
        mod.main(["run", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])


def test_run_refuses_a_changed_engine(tmp_path, monkeypatch):
    mod, _ = _initialized(tmp_path, monkeypatch)
    monkeypatch.setattr(
        mod, "fetch_model_facts", lambda host, tag: {"digest": "d1", "engine": "0.32.14"}
    )
    monkeypatch.setattr(mod.cli, "run", lambda *a, **k: pytest.fail("model was called"))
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
    assert (args.taskset, args.think_modes) == ("tuning-v1", ["off"])
    assert not hasattr(args, "tiers")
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
    _write_canned_round(run / "round-1", notes="Prefer a search for live facts.")
    capsys.readouterr()
    mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    assert "NEXT: stop" in capsys.readouterr().out
    assert json.loads((run / "best.json").read_text())["round"] == 0
    assert json.loads((run / "best.json").read_text())["notes_sha256"] is None


def test_score_keeps_an_improving_round_as_best(tmp_path, monkeypatch, capsys):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    _write_canned_round(run / "round-1", judged_pass=True, notes="Prefer a search for live facts.")
    capsys.readouterr()
    mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    out = capsys.readouterr().out
    assert "NEXT: review" in out
    best = json.loads((run / "best.json").read_text())
    assert best["round"] == 1
    assert best["notes_sha256"]


def test_a_round_after_a_stop_is_neither_run_nor_scored(tmp_path, monkeypatch, capsys):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    _write_canned_round(run / "round-1", notes="Prefer a search for live facts.")
    mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    assert "NEXT: stop" in capsys.readouterr().out

    _write_canned_round(run / "round-2", judged_pass=True, notes="Search for anything live.")
    with pytest.raises(SystemExit, match="ended the loop"):
        mod.main(["score", "--model", "m:1", "--round", "2", "--runs-root", str(tmp_path)])
    assert len(json.loads((run / "rounds.json").read_text())) == 2
    assert json.loads((run / "best.json").read_text())["round"] == 0

    monkeypatch.setattr(mod.cli, "run", lambda *a, **k: pytest.fail("model was called"))
    with pytest.raises(SystemExit, match="ended the loop"):
        mod.main(["run", "--model", "m:1", "--round", "2", "--runs-root", str(tmp_path)])


def test_redo_message_keeps_the_round_notes(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    (run / "round-1").mkdir()
    (run / "round-1" / "notes.txt").write_text("Prefer a search for live facts.")
    (run / "round-1" / "report.json").write_text("{}")
    with pytest.raises(SystemExit, match=r"keep notes\.txt"):
        mod.main(["run", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])


def test_score_refuses_to_skip_a_round(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-1", notes="Prefer a search for live facts.")
    with pytest.raises(SystemExit, match="in order"):
        mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])


def test_score_refuses_round_zero_scored_with_notes(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0", notes="Prefer a search for live facts.")
    with pytest.raises(SystemExit, match="round 0"):
        mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    assert not (run / "rounds.json").exists()


def test_score_refuses_a_report_run_with_other_notes(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    _write_canned_round(run / "round-1", notes="Prefer a search for live facts.")
    (run / "round-1" / "notes.txt").write_text("Notes edited after the run.")
    with pytest.raises(SystemExit, match="notes"):
        mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])
    assert len(json.loads((run / "rounds.json").read_text())) == 1


def test_score_refuses_a_later_round_run_without_notes(tmp_path, monkeypatch):
    mod, run = _initialized(tmp_path, monkeypatch)
    _write_canned_round(run / "round-0")
    mod.main(["score", "--model", "m:1", "--round", "0", "--runs-root", str(tmp_path)])
    _write_canned_round(run / "round-1")
    (run / "round-1" / "notes.txt").write_text("Prefer a search for live facts.")
    with pytest.raises(SystemExit, match="notes"):
        mod.main(["score", "--model", "m:1", "--round", "1", "--runs-root", str(tmp_path)])


# ---- prompt_notes_accept ----


def _accept_ready(tmp_path, monkeypatch, *, best_round: int = 1):
    """A tuned run directory ready for `run`, with every model call stubbed to fail."""
    mod = _load("prompt_notes_accept")
    monkeypatch.setattr(
        mod.tune,
        "fetch_model_facts",
        lambda host, tag: {"digest": "d1", "engine": mod.tune.PINNED_ENGINE},
    )
    mod.tune.main(["init", "--model", "m:1", "--runs-root", str(tmp_path)])
    run = tmp_path / "m_1"
    notes = "Prefer a search for live facts."
    (run / "round-1").mkdir()
    (run / "round-1" / "notes.txt").write_text(notes)
    sha = notes_sha256(notes) if best_round else None
    (run / "best.json").write_text(
        json.dumps({"round": best_round, "notes_sha256": sha, "score": 0.5})
    )
    monkeypatch.setattr(mod.cli, "run", lambda *a, **k: pytest.fail("model was called"))
    monkeypatch.setattr(mod, "resident_models", lambda host: ["m:1"])
    return mod, run


def _accept_runnable(tmp_path, monkeypatch):
    """A ready run whose model calls are stubbed to succeed, recording their order."""
    mod, run = _accept_ready(tmp_path, monkeypatch)
    events: list[str] = []

    def fake_run(args):
        events.append("untuned" if args.no_prompt_notes else "tuned")
        return _report(_task_result("r1", 3, n=8))

    class _Recording(_Surface):
        async def generate(self, request, *, think):
            if request.messages[0].role == "user":
                events.append("warm-up")
            return await super().generate(request, think=think)

    monkeypatch.setattr(mod.cli, "run", fake_run)
    monkeypatch.setattr(mod.tune, "NativeChatSurface", _Recording)
    return mod, run, events


def _accept_graded(tmp_path, monkeypatch, *, policies=("strict", "lenient", "holistic"), **pair):
    """An acceptance directory with canned reports and verdicts for tag m:1."""
    mod, run = _accept_ready(tmp_path, monkeypatch)
    canned = _pair(**pair)
    relabel = {UNTUNED_LABEL: "m:1#untuned", TUNED_LABEL: "m:1"}
    for side in ("untuned", "tuned"):
        canned[side].model_tag = "m:1"
    key = {i: {**m, "model": relabel[m["model"]]} for i, m in canned["key"].items()}
    acceptance = run / "acceptance"
    (acceptance / "grade").mkdir(parents=True)
    (acceptance / "untuned.json").write_text(to_json(canned["untuned"]))
    (acceptance / "tuned.json").write_text(to_json(canned["tuned"]))
    (acceptance / "notes.txt").write_text(NOTES)
    (acceptance / "grade" / "key.json").write_text(json.dumps(key))
    for side in ("untuned", "tuned"):
        (acceptance / f"capture_{side}.out").write_text(f"capture {side}\n")
    rows = "\n".join(
        json.dumps({"id": i, "analysis": "ok", "verdict": v["verdict"], "score": 1.0})
        for i, v in canned["strict"].items()
    )
    for policy in policies:
        (acceptance / "grade" / f"verdicts_{policy}.jsonl").write_text(rows + "\n")
    return mod, run


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_decide_requires_the_captures(tmp_path, monkeypatch):
    mod, run = _accept_graded(tmp_path, monkeypatch)
    (run / "acceptance" / "capture_tuned.out").unlink()
    with pytest.raises(SystemExit, match="capture_tuned"):
        mod.main(_decide_argv(tmp_path))
    assert not (run / "acceptance" / "decision.json").exists()


def test_decide_requires_the_tested_notes(tmp_path, monkeypatch):
    mod, run = _accept_graded(tmp_path, monkeypatch)
    (run / "acceptance" / "notes.txt").unlink()
    with pytest.raises(SystemExit, match=r"notes\.txt is missing"):
        mod.main(_decide_argv(tmp_path))
    assert not (run / "acceptance" / "decision.json").exists()


def _decide_argv(tmp_path):
    return [
        "decide",
        "--model",
        "m:1",
        "--runs-root",
        str(tmp_path),
        "--notes-root",
        str(tmp_path / "pkg"),
    ]


def test_accept_run_refuses_when_already_decided(tmp_path, monkeypatch):
    mod, run = _accept_ready(tmp_path, monkeypatch)
    (run / "acceptance").mkdir()
    (run / "acceptance" / "decision.json").write_text("{}")
    with pytest.raises(SystemExit, match="one shot"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path), "--restart"])


def test_accept_run_refuses_when_round_zero_is_best(tmp_path, monkeypatch):
    mod, _ = _accept_ready(tmp_path, monkeypatch, best_round=0)
    with pytest.raises(SystemExit, match="ships untuned"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])


def test_accept_run_needs_restart_for_a_partial_run(tmp_path, monkeypatch):
    mod, run = _accept_ready(tmp_path, monkeypatch)
    (run / "acceptance").mkdir()
    with pytest.raises(SystemExit, match="--restart"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])


@pytest.mark.parametrize("changed,word", [("digest", "digest"), ("engine", "engine")])
def test_accept_run_refuses_a_changed_build_before_any_model_call(
    tmp_path, monkeypatch, changed, word
):
    mod, run = _accept_ready(tmp_path, monkeypatch)
    if changed == "digest":
        facts = {"digest": "d2", "engine": mod.tune.PINNED_ENGINE}
    else:
        facts = {"digest": "d1", "engine": "0.32.14"}
    monkeypatch.setattr(mod.tune, "fetch_model_facts", lambda host, tag: facts)
    with pytest.raises(SystemExit, match=word):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])
    assert not (run / "acceptance").exists()


def test_accept_run_refuses_notes_that_moved_since_scoring(tmp_path, monkeypatch):
    mod, run = _accept_ready(tmp_path, monkeypatch)
    (run / "round-1" / "notes.txt").write_text("Different notes.")
    with pytest.raises(SystemExit, match=r"best\.json"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])


def test_accept_run_pairs_untuned_then_tuned_and_builds_one_blind_set(tmp_path, monkeypatch):
    mod, run = _accept_ready(tmp_path, monkeypatch)
    calls = []

    def fake_run(args):
        calls.append(args)
        return _report(_task_result("r1", 3, n=8))

    monkeypatch.setattr(mod.cli, "run", fake_run)
    monkeypatch.setattr(mod.tune, "NativeChatSurface", _Surface)
    mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])

    untuned, tuned = calls
    acceptance = run / "acceptance"
    for args in calls:
        assert (args.taskset, args.think_modes) == ("v1", ["off"])
        assert not hasattr(args, "tiers")
        assert (args.samples, args.temperature, args.seed) == (8, 0.7, 7)
        assert args.host_label == "mini"
    assert untuned.no_prompt_notes is True
    assert tuned.prompt_notes_file == str(acceptance / "notes.txt")
    assert (acceptance / "notes.txt").read_text() == "Prefer a search for live facts."
    assert "########## m:1#untuned ##########" in (acceptance / "capture_untuned.out").read_text()
    assert "########## m:1 ##########" in (acceptance / "capture_tuned.out").read_text()
    key = json.loads((acceptance / "grade" / "key.json").read_text())
    blind = json.loads((acceptance / "grade" / "blind_items.json").read_text())
    assert {meta["model"] for meta in key.values()} == {"m:1#untuned", "m:1"}
    assert len(blind) == len(key) > 0
    assert all("m:1" not in json.dumps(item) for item in blind)
    for name in ("untuned.json", "tuned.json"):
        assert (acceptance / name).is_file()

    with pytest.raises(SystemExit, match="finished run"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])


def test_accept_run_never_restarts_a_finished_run(tmp_path, monkeypatch):
    mod, run, events = _accept_runnable(tmp_path, monkeypatch)
    mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])
    acceptance = run / "acceptance"
    before = {p.name: p.read_bytes() for p in acceptance.rglob("*") if p.is_file()}
    with pytest.raises(SystemExit, match="finished run"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path), "--restart"])
    after = {p.name: p.read_bytes() for p in acceptance.rglob("*") if p.is_file()}
    assert before == after
    assert events.count("untuned") == 1
    assert not list(run.glob("acceptance.aborted-*"))


def test_accept_run_restart_sets_a_partial_run_aside(tmp_path, monkeypatch):
    mod, run, _ = _accept_runnable(tmp_path, monkeypatch)
    partial = run / "acceptance"
    partial.mkdir()
    (partial / "untuned.json").write_text("half a run")
    mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path), "--restart"])
    (aborted,) = run.glob("acceptance.aborted-*")
    assert (aborted / "untuned.json").read_text() == "half a run"
    assert (run / "acceptance" / "grade" / "key.json").is_file()


def test_accept_run_warms_up_before_the_untuned_leg(tmp_path, monkeypatch):
    mod, _, events = _accept_runnable(tmp_path, monkeypatch)
    mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])
    assert events[:3] == ["warm-up", "untuned", "tuned"]
    assert events.count("warm-up") == 1


@pytest.mark.parametrize("bad_call,when", [(0, "warm-up"), (1, "untuned"), (3, "after")])
def test_accept_run_refuses_while_another_model_is_resident(tmp_path, monkeypatch, bad_call, when):
    mod, run, events = _accept_runnable(tmp_path, monkeypatch)
    calls = []

    def resident(host):
        calls.append(host)
        return ["m:1", "gemma4:26b-mlx"] if len(calls) - 1 == bad_call else ["m:1"]

    monkeypatch.setattr(mod, "resident_models", resident)
    with pytest.raises(SystemExit, match=f"(?s){when}.*gemma4:26b-mlx") as exc:
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])
    assert "m:1," not in str(exc.value)
    assert not (run / "acceptance" / "grade" / "key.json").exists()
    if bad_call == 0:
        assert events == []
    if bad_call == 1:
        assert events == ["warm-up"]


def test_accept_run_rechecks_the_build_after_the_legs(tmp_path, monkeypatch):
    mod, run, events = _accept_runnable(tmp_path, monkeypatch)
    facts = iter(
        [
            {"digest": "d1", "engine": mod.tune.PINNED_ENGINE},
            {"digest": "d2", "engine": mod.tune.PINNED_ENGINE},
        ]
    )
    monkeypatch.setattr(mod.tune, "fetch_model_facts", lambda host, tag: next(facts))
    with pytest.raises(SystemExit, match="digest"):
        mod.main(["run", "--model", "m:1", "--runs-root", str(tmp_path)])
    assert events.count("tuned") == 1
    assert not (run / "acceptance" / "grade" / "key.json").exists()


def test_resident_models_reads_api_ps(monkeypatch):
    mod = _load("prompt_notes_accept")
    seen = []

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(url, timeout):
        seen.append(url)
        body = {"models": [{"name": "m:1", "model": "m:1"}, {"model": "gemma4:26b-mlx"}]}
        return _Response(json.dumps(body).encode())

    monkeypatch.setattr(mod.tune.urllib.request, "urlopen", fake_urlopen)
    assert mod.resident_models("http://mini:11434/") == ["m:1", "gemma4:26b-mlx"]
    assert seen == ["http://mini:11434/api/ps"]


def test_decide_requires_all_three_policies(tmp_path, monkeypatch):
    mod, _ = _accept_graded(tmp_path, monkeypatch, policies=("strict", "lenient"))
    with pytest.raises(SystemExit, match="holistic"):
        mod.main(_decide_argv(tmp_path))


def test_decide_requires_every_blind_id_in_every_policy(tmp_path, monkeypatch):
    mod, run = _accept_graded(tmp_path, monkeypatch)
    path = run / "acceptance" / "grade" / "verdicts_lenient.jsonl"
    path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
    with pytest.raises(SystemExit, match="lenient"):
        mod.main(_decide_argv(tmp_path))
    assert not (run / "acceptance" / "decision.json").exists()


def test_decide_writes_record_and_ships_accepted_notes(tmp_path, monkeypatch):
    mod, run = _accept_graded(tmp_path, monkeypatch)
    code = mod.main(_decide_argv(tmp_path))
    decision = json.loads((run / "acceptance" / "decision.json").read_text())
    assert code == 0 and decision["accepted"] is True
    assert (tmp_path / "pkg" / "m_1.txt").read_text() == (
        run / "acceptance" / "notes.txt"
    ).read_text()
    assert decision["model_tag"] == "m:1"
    assert decision["notes_sha256"] == notes_sha256(NOTES)
    assert len(decision["untuned_sha256"]) == len(decision["tuned_sha256"]) == 64
    grade = run / "acceptance" / "grade"
    assert decision["key_sha256"] == _sha(grade / "key.json")
    assert decision["verdicts_sha256"] == {
        p: _sha(grade / f"verdicts_{p}.jsonl") for p in ("strict", "lenient", "holistic")
    }
    assert decision["capture_untuned_sha256"] == _sha(run / "acceptance" / "capture_untuned.out")
    assert decision["capture_tuned_sha256"] == _sha(run / "acceptance" / "capture_tuned.out")
    assert {r["name"] for r in decision["rules"]} >= {"tool_agentic_gain", "voice_latency"}
    assert decision["untuned_counts"] and decision["tuned_counts"] and decision["decided_at"]
    with pytest.raises(SystemExit, match="one shot"):
        mod.main(_decide_argv(tmp_path))


def test_decide_rejects_and_ships_nothing(tmp_path, monkeypatch):
    mod, run = _accept_graded(tmp_path, monkeypatch, safety=(8, 5))
    code = mod.main(_decide_argv(tmp_path))
    decision = json.loads((run / "acceptance" / "decision.json").read_text())
    assert code == 3 and decision["accepted"] is False
    assert not (tmp_path / "pkg").exists()
