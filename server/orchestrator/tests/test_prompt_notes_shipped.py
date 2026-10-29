# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import json
from pathlib import Path

import pytest

import orchestrator.prompt_notes
from orchestrator.eval.separation import load_scored_entities
from orchestrator.prompt_notes import notes_file_name, notes_sha256, validate_notes

RUNS = Path(__file__).resolve().parents[1] / "eval" / "tuning" / "v1" / "runs"
SHIPPED = sorted(Path(orchestrator.prompt_notes.__file__).parent.glob("*.txt"))


def test_every_shipped_notes_file_is_valid():
    for path in SHIPPED:
        text = path.read_text(encoding="utf-8")
        assert validate_notes(text, forbidden_entities=load_scored_entities()) == [], path.name


def _assert_accepted(path: Path, runs: Path) -> None:
    record = runs / path.stem / "acceptance" / "decision.json"
    decision = json.loads(record.read_text(encoding="utf-8"))
    assert decision["accepted"] is True, path.name
    assert notes_file_name(decision["model_tag"]) == path.name, path.name
    assert decision["notes_sha256"] == notes_sha256(path.read_text(encoding="utf-8")), path.name


def test_every_shipped_notes_file_has_a_matching_accepted_decision():
    for path in SHIPPED:
        _assert_accepted(path, RUNS)


def _shipped(tmp_path: Path, tag: str) -> Path:
    notes = "Prefer a search for live facts."
    path = tmp_path / "pkg" / "m_1.txt"
    path.parent.mkdir()
    path.write_text(notes, encoding="utf-8")
    record = tmp_path / "runs" / "m_1" / "acceptance" / "decision.json"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"accepted": True, "model_tag": tag, "notes_sha256": notes_sha256(notes)}),
        encoding="utf-8",
    )
    return path


def test_a_decision_for_the_file_passes(tmp_path):
    _assert_accepted(_shipped(tmp_path, "m:1"), tmp_path / "runs")


def test_a_decision_for_another_tag_fails(tmp_path):
    with pytest.raises(AssertionError):
        _assert_accepted(_shipped(tmp_path, "m:2"), tmp_path / "runs")
