# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The committed comparison.json is exactly what the build script produces (#415)."""

from pathlib import Path

from orchestrator.eval.comparison_build import build_comparison_text


def test_committed_comparison_matches_build():
    built = build_comparison_text(
        Path("eval/baselines/v1"),
        Path("eval/comparison/v1/models.json"),
        Path("eval/comparison/v1/untuned"),
    )
    assert built == Path("eval/comparison/v1/comparison.json").read_text()
