# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import json
from pathlib import Path

import orchestrator.prompt_notes
from orchestrator.eval.separation import load_scored_entities
from orchestrator.prompt_notes import notes_sha256, validate_notes

RUNS = Path(__file__).resolve().parents[1] / "eval" / "tuning" / "v1" / "runs"
SHIPPED = sorted(Path(orchestrator.prompt_notes.__file__).parent.glob("*.txt"))


def test_every_shipped_notes_file_is_valid():
    for path in SHIPPED:
        assert validate_notes(path.read_text(), forbidden_entities=load_scored_entities()) == [], (
            path.name
        )


def test_every_shipped_notes_file_has_a_matching_accepted_decision():
    for path in SHIPPED:
        decision = json.loads((RUNS / path.stem / "acceptance" / "decision.json").read_text())
        assert decision["accepted"] is True, path.name
        assert decision["notes_sha256"] == notes_sha256(path.read_text()), path.name
