# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guard: every workflow in this repository runs on a GitHub-hosted runner.

The public repository has no self-hosted job. The post-merge self-hosted tier (the GPU
suite and the signed release) lives in the private sotto-ops repository, so no workflow
here may name a self-hosted runner, read a ``CI_RUNNER_*`` variable, or hang a job off
``GPU_CI_ENABLED``. There is no exemption list. Workflow text is parsed only; nothing
touches the network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
# GitHub runs both suffixes, so the guard globs both.
WORKFLOWS = sorted(p for p in WORKFLOWS_DIR.iterdir() if p.suffix in {".yml", ".yaml"})
HOSTED_LABELS = {"ubuntu-latest", "macos-latest"}
FORBIDDEN_TEXT = ("CI_RUNNER_", "GPU_CI_ENABLED", "self-hosted")
REMOVED_WORKFLOWS = {"ci-gpu.yml", "release.yml"}


def _jobs(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())["jobs"]


def test_workflows_are_found() -> None:
    assert {p.name for p in WORKFLOWS} >= {"ci.yml", "docker-images.yml", "version-bump.yml"}


def test_the_self_hosted_workflows_live_in_the_ops_repo() -> None:
    assert not {p.name for p in WORKFLOWS} & REMOVED_WORKFLOWS


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_self_hosted_label_or_runner_variable(path: Path) -> None:
    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        code = line.split("#", 1)[0]
        for token in FORBIDDEN_TEXT:
            assert token not in code, f"{path.name}:{line_number} mentions {token}"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_job_names_a_hosted_label_and_a_timeout(path: Path) -> None:
    for name, job in _jobs(path).items():
        runs_on = job.get("runs-on")
        assert isinstance(runs_on, str) and runs_on in HOSTED_LABELS, (
            f"{path.name}:{name} runs-on {runs_on!r} is not one of {sorted(HOSTED_LABELS)}"
        )
        assert job.get("timeout-minutes"), f"{path.name}:{name} has no timeout-minutes"


def test_image_builds_use_separate_gha_cache_scopes() -> None:
    text = (WORKFLOWS_DIR / "docker-images.yml").read_text()
    lines = [ln.strip() for ln in text.splitlines() if "type=gha" in ln]
    assert lines, "docker-images.yml no longer uses the gha cache"
    scopes = [ln.split("scope=", 1)[1].split(",")[0] for ln in lines if "scope=" in ln]
    assert len(scopes) == len(lines), "a type=gha cache entry has no scope"
    assert set(scopes) == {"orchestrator", "tts", "stt", "sidecar"}


def test_the_curl_installs_of_the_swift_tools_retry() -> None:
    text = (WORKFLOWS_DIR / "ci.yml").read_text()
    for line in text.splitlines():
        if "curl " in line and "swift" in line.lower() and "-o" in line:
            assert "--retry" in line, line.strip()
