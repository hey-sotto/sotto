# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Drift-checks the committed evaluation pages against the generator's output.

Regenerates both `docs/evaluations.html` and `docs/evaluations-methodology.html`
in memory from the committed eval data and templates, and asserts byte-equality
with the committed files. This is what stops the pages from drifting out of
sync with the data they claim to reflect: any change to a committed eval
artifact or a pagegen template must be followed by regenerating and committing
the docs, or this test fails the gate.
"""

from pathlib import Path

from orchestrator.eval.pagegen.assemble import render_methodology_html, render_summary_html

# server/orchestrator, so the committed data resolves from any working directory.
ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "eval"
TEMPLATES = ROOT / "src/orchestrator/eval/pagegen/templates"
# test_drift.py lives at server/orchestrator/tests/eval/pagegen/, so the repo root
# is parents[5] (pagegen, eval, tests, orchestrator, server, <repo>).
DOCS = Path(__file__).resolve().parents[5] / "docs"


def test_summary_page_matches_committed():
    assert render_summary_html(DATA, TEMPLATES) == (DOCS / "evaluations.html").read_text(
        encoding="utf-8"
    )


def test_methodology_page_matches_committed():
    assert render_methodology_html(DATA, TEMPLATES) == (
        DOCS / "evaluations-methodology.html"
    ).read_text(encoding="utf-8")
