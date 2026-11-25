# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the GPU workflow loads a model only when the owner allows it.

`.github/workflows/ci-gpu.yml` runs the live-model suite on the Mac mini, which
loads the served model into memory. The mini is also the owner's working machine,
so pull requests must not load a large model by default (#463). The job runs on a
pull request only when the repository variable `GPU_CI_ENABLED` is `true`, and a
manual dispatch always runs it, since starting one by hand is itself the consent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
GPU_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci-gpu.yml"


@pytest.fixture(scope="module")
def gpu_job() -> dict[str, Any]:
    workflow = yaml.safe_load(GPU_WORKFLOW.read_text())
    return workflow["jobs"]["orchestrator-gpu"]


def test_gpu_job_is_gated_on_the_repository_switch(gpu_job: dict[str, Any]) -> None:
    condition = " ".join(str(gpu_job.get("if", "")).split())
    assert "vars.GPU_CI_ENABLED == 'true'" in condition


def test_a_manual_dispatch_still_runs_the_gpu_job(gpu_job: dict[str, Any]) -> None:
    condition = " ".join(str(gpu_job.get("if", "")).split())
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "||" in condition
