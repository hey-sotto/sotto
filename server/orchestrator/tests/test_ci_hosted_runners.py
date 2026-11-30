# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard: every pull-request workflow runs on a GitHub-hosted runner.

The public repository has no self-hosted job on a pull request. The post-merge
self-hosted tier (GPU suite, signed release) lives in the sotto-ops repository. Until
the move branch removes ``release.yml`` and ``ci-gpu.yml`` from this repository they are
the only two workflows allowed to name a self-hosted runner. Workflow text is parsed
only; nothing touches the network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
SELF_HOSTED_ALLOWED = {"release.yml", "ci-gpu.yml"}
HOSTED_LABELS = {"ubuntu-latest", "macos-latest"}
HOSTED = [p for p in WORKFLOWS if p.name not in SELF_HOSTED_ALLOWED]


def _jobs(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())["jobs"]


def test_hosted_workflows_are_found() -> None:
    assert {p.name for p in HOSTED} >= {"ci.yml", "docker-images.yml", "version-bump.yml"}


@pytest.mark.parametrize("path", HOSTED, ids=lambda p: p.name)
def test_no_self_hosted_label_or_runner_variable(path: Path) -> None:
    text = path.read_text()
    assert "CI_RUNNER_" not in text, f"{path.name} still reads a CI_RUNNER_* variable"
    for name, job in _jobs(path).items():
        runs_on = str(job.get("runs-on", ""))
        assert "self-hosted" not in runs_on, f"{path.name}:{name} runs on a self-hosted runner"


@pytest.mark.parametrize("path", HOSTED, ids=lambda p: p.name)
def test_every_job_names_a_hosted_label_and_a_timeout(path: Path) -> None:
    for name, job in _jobs(path).items():
        assert job.get("runs-on") in HOSTED_LABELS, (
            f"{path.name}:{name} runs-on {job.get('runs-on')!r}"
        )
        assert job.get("timeout-minutes"), f"{path.name}:{name} has no timeout-minutes"
