# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The committed comparison.json is exactly what the build script produces (#415)."""

from pathlib import Path

from orchestrator.eval.comparison_build import build_comparison_text

# server/orchestrator, so the committed data resolves from any working directory.
ROOT = Path(__file__).resolve().parents[2]


def test_committed_comparison_matches_build():
    built = build_comparison_text(
        ROOT / "eval/baselines/v1",
        ROOT / "eval/comparison/v1/models.json",
        ROOT / "eval/comparison/v1/untuned",
    )
    assert built == (ROOT / "eval/comparison/v1/comparison.json").read_text(encoding="utf-8")
