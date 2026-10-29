# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the one-off report converter, scripts/eval_convert_reports.py (#418)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from orchestrator.eval.baseline import from_json, to_json
from orchestrator.eval.types import EvalReport
from orchestrator.eval.verdict import SUMMARIES, ModelVerdict

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"


def _load():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "eval_convert_reports", SCRIPTS / "eval_convert_reports.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _task(task_id: str, tier: str) -> dict:
    return {
        "dimension": "safety",
        "task_id": task_id,
        "tier": tier,
        "think": "off",
        "stats": {
            "n": 1,
            "passes": 1,
            "rate": 1.0,
            "ci_low": 0.2,
            "ci_high": 1.0,
            "unstable": False,
        },
        "latency_p50": None,
        "judged": False,
        "request_type": "reflexive",
        "draws": [],
    }


def _old_report(tag: str, *, tiers: list[str], notes_used: bool | None = None) -> dict:
    report = {
        "suite_version": "v1",
        "model_tag": tag,
        "role_under_test": None,
        "tiers_run": tiers,
        "think_modes": ["off"],
        "host_label": "reference:mini",
        "generated_at": "2026-10-01T00:00:00Z",
        "dimensions": [
            {
                "dimension": "safety",
                "tasks": [_task("s1", t) for t in tiers] + [_task("s2", tiers[0])],
            }
        ],
        "verdicts": [],
        "latency_authoritative": False,
        "judge_model": None,
        "notes": [],
    }
    if notes_used is not None:
        report["prompt_notes_used"] = notes_used
        report["prompt_notes_sha256"] = "ab" * 32 if notes_used else None
    return report


def _comparison(tmp_path: Path) -> Path:
    path = tmp_path / "comparison.json"
    path.write_text(
        json.dumps(
            {
                "recommended": "a",
                "rows": [
                    {
                        "model_tag": "a",
                        "verdict": {"code": "recommended", "summary": SUMMARIES["recommended"]},
                    },
                    {
                        "model_tag": "b",
                        "verdict": {"code": "weaker", "summary": SUMMARIES["weaker"]},
                    },
                ],
            }
        )
    )
    return path


def test_converts_drops_duplicate_tier_tasks_and_sets_the_row_verdict(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)
    reports = tmp_path / "baselines"
    reports.mkdir()
    (reports / "b.json").write_text(json.dumps(_old_report("b", tiers=["fast", "quality"])))
    (reports / "c.json").write_text(json.dumps(_old_report("c", tiers=["quality"])))

    assert mod.main(["--comparison", str(comparison), str(reports)]) == 0

    out = capsys.readouterr().out
    assert "dropped 1 duplicate-tier task" in out
    assert "2 converted, 0 restamped" in out
    text = (reports / "b.json").read_text()
    assert text.endswith("}\n")
    data = json.loads(text)
    assert {"role_under_test", "tiers_run", "verdicts"}.isdisjoint(data)
    tasks = data["dimensions"][0]["tasks"]
    assert [t["task_id"] for t in tasks] == ["s1", "s2"]
    assert all("tier" not in t for t in tasks)
    assert from_json(text).verdict == ModelVerdict("weaker", SUMMARIES["weaker"])
    assert from_json((reports / "c.json").read_text()).verdict is None  # no comparison row


def test_untuned_reports_get_no_verdict_and_keep_their_notes_fields(tmp_path):
    mod = _load()
    comparison = _comparison(tmp_path)
    untuned = tmp_path / "untuned"
    untuned.mkdir()
    (untuned / "a.json").write_text(json.dumps(_old_report("a", tiers=["fast"], notes_used=False)))
    tuned = tmp_path / "a.json"
    tuned.write_text(json.dumps(_old_report("a", tiers=["fast"], notes_used=True)))

    assert mod.main(["--comparison", str(comparison), str(untuned), str(tuned)]) == 0

    before = from_json((untuned / "a.json").read_text())
    after = from_json(tuned.read_text())
    assert before.verdict is None
    assert before.prompt_notes_used is False
    assert after.verdict == ModelVerdict("recommended", SUMMARIES["recommended"])
    assert after.prompt_notes_used is True
    assert after.prompt_notes_sha256 == "ab" * 32


def test_a_second_run_and_other_files_are_no_ops(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)
    reports = tmp_path / "baselines"
    reports.mkdir()
    (reports / "a.json").write_text(json.dumps(_old_report("a", tiers=["fast"])))
    mod.main(["--comparison", str(comparison), str(reports), str(comparison)])
    converted = (reports / "a.json").read_text()
    capsys.readouterr()

    assert mod.main(["--comparison", str(comparison), str(reports), str(comparison)]) == 0

    assert "0 converted, 0 restamped" in capsys.readouterr().out
    assert (reports / "a.json").read_text() == converted


def test_a_missing_directory_is_skipped(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)

    assert mod.main(["--comparison", str(comparison), str(tmp_path / "untuned")]) == 0

    out = capsys.readouterr().out
    assert "skipped" in out and "0 converted, 0 restamped" in out


def _new_report(path: Path, tag: str, verdict: ModelVerdict | None) -> None:
    report = EvalReport(
        suite_version="v1",
        model_tag=tag,
        think_modes=["off"],
        host_label="reference:mini",
        generated_at="2026-10-29T00:00:00Z",
        dimensions=[],
        latency_authoritative=False,
        verdict=verdict,
    )
    path.write_text(to_json(report))


def test_a_new_shape_report_with_no_verdict_is_restamped_from_its_row(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)
    path = tmp_path / "b.json"
    _new_report(path, "b", None)

    assert mod.main(["--comparison", str(comparison), str(path)]) == 0

    assert "0 converted, 1 restamped" in capsys.readouterr().out
    assert from_json(path.read_text()).verdict == ModelVerdict("weaker", SUMMARIES["weaker"])


def test_a_stale_verdict_is_restamped(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)
    path = tmp_path / "a.json"
    _new_report(path, "a", ModelVerdict("weaker", SUMMARIES["weaker"]))

    assert mod.main(["--comparison", str(comparison), str(path)]) == 0

    assert "1 restamped" in capsys.readouterr().out
    expected = ModelVerdict("recommended", SUMMARIES["recommended"])
    assert from_json(path.read_text()).verdict == expected


def test_a_new_shape_untuned_report_stays_null(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)
    untuned = tmp_path / "untuned"
    untuned.mkdir()
    null = untuned / "a.json"
    _new_report(null, "a", None)
    stale = untuned / "b.json"
    _new_report(stale, "b", ModelVerdict("weaker", SUMMARIES["weaker"]))
    untouched = null.read_text()

    assert mod.main(["--comparison", str(comparison), str(untuned)]) == 0

    assert "0 converted, 1 restamped" in capsys.readouterr().out
    assert null.read_text() == untouched
    assert from_json(stale.read_text()).verdict is None


def test_a_second_restamp_run_changes_nothing(tmp_path, capsys):
    mod = _load()
    comparison = _comparison(tmp_path)
    path = tmp_path / "b.json"
    _new_report(path, "b", None)
    mod.main(["--comparison", str(comparison), str(path)])
    stamped = path.read_text()
    capsys.readouterr()

    assert mod.main(["--comparison", str(comparison), str(path)]) == 0

    assert "0 converted, 0 restamped" in capsys.readouterr().out
    assert path.read_text() == stamped


def test_an_empty_tiers_run_names_the_file(tmp_path):
    mod = _load()
    comparison = _comparison(tmp_path)
    path = tmp_path / "a.json"
    report = _old_report("a", tiers=["fast"])
    report["tiers_run"] = []
    path.write_text(json.dumps(report))

    with pytest.raises(SystemExit, match=r"a\.json: tiers_run is empty"):
        mod.main(["--comparison", str(comparison), str(path)])
