# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard for the committed packaged baselines under eval/baselines/<SUITE_VERSION>/.

These JSON files are generated on the reference host (docs/benchmarks/model-tiers.md,
"Sotto Evaluation baselines") and committed, not gitignored. This test loads
whatever is committed and checks it is self-consistent. It skips cleanly when
none are present yet, which is the state until Task E2's generation step runs
on a live-model host.
"""

from pathlib import Path

import pytest

from orchestrator.eval.baseline import SUITE_VERSION, from_json

BASE = Path(__file__).resolve().parents[2] / "eval" / "baselines" / SUITE_VERSION


def test_committed_baselines_load_and_are_reference_latency():
    files = sorted(BASE.glob("*.json")) if BASE.exists() else []
    if not files:
        pytest.skip("no committed baselines yet (generated on the reference host)")
    for f in files:
        r = from_json(f.read_text())
        assert r.suite_version == SUITE_VERSION
        assert r.latency_authoritative is False  # a packaged baseline is a reference figure
        assert r.model_tag
