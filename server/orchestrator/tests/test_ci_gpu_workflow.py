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


EXPECTED_CONDITION = "github.event_name == 'workflow_dispatch' || vars.GPU_CI_ENABLED == 'true'"


def test_gpu_job_runs_on_dispatch_or_when_the_switch_is_on(gpu_job: dict[str, Any]) -> None:
    # An exact match, so a condition that joins the halves with && (dispatch blocked
    # unless the switch is on) or appends a clause cannot pass.
    condition = " ".join(str(gpu_job.get("if", "")).split())
    assert condition == EXPECTED_CONDITION
