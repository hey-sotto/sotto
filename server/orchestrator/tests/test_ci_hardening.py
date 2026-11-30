# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guards for CI supply-chain hardening and the engine's dependency parsing.

Covers three rules: every workflow ``uses:`` is pinned to a full commit SHA, the Docker image
build disables provenance, SBOM and build-record upload, and ``parse_deps`` reads "depends on"
comment lines only from trusted authors. Nothing here touches the network: workflows are only
parsed and ``parse_deps`` runs against fake issue JSON.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DOCKER_IMAGES = WORKFLOWS / "docker-images.yml"
NEXT_ISSUE = REPO_ROOT / "automation" / "next_issue.py"

_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)", re.MULTILINE)
_PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _workflow_files() -> list[Path]:
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


# --- action pinning -------------------------------------------------------------------


@pytest.mark.parametrize("path", _workflow_files(), ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_full_commit_sha(path: Path) -> None:
    unpinned = [
        ref
        for ref in _USES.findall(path.read_text())
        if not ref.startswith("./") and not _PINNED.match(ref)
    ]
    assert unpinned == [], f"{path.name} has actions not pinned to a 40-hex SHA: {unpinned}"


def test_workflows_are_found() -> None:
    assert len(_workflow_files()) >= 5


# --- docker-images.yml ----------------------------------------------------------------


def _docker_job() -> dict[str, Any]:
    return yaml.safe_load(DOCKER_IMAGES.read_text())["jobs"]["build"]


def test_docker_build_steps_disable_provenance_and_sbom() -> None:
    steps = [s for s in _docker_job()["steps"] if "build-push-action" in s.get("uses", "")]
    assert len(steps) == 4
    for step in steps:
        assert step["with"]["provenance"] is False, step["name"]
        assert step["with"]["sbom"] is False, step["name"]


def test_docker_job_disables_build_summary_and_record_upload() -> None:
    env = _docker_job()["env"]
    assert str(env["DOCKER_BUILD_SUMMARY"]).lower() == "false"
    assert str(env["DOCKER_BUILD_RECORD_UPLOAD"]).lower() == "false"


# --- parse_deps author filter ---------------------------------------------------------


@pytest.fixture
def next_issue() -> ModuleType:
    spec = importlib.util.spec_from_file_location("next_issue_under_test", NEXT_ISSUE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _comment(login: str, body: str) -> dict[str, Any]:
    return {"author": {"login": login}, "body": body}


def _with_comments(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, comments: list[dict[str, Any]]
) -> None:
    monkeypatch.setattr(module, "_gh_json", lambda args: {"comments": comments})


def test_outsider_comment_adds_no_dependency(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _with_comments(monkeypatch, next_issue, [_comment("stranger", "Depends on: #7")])
    assert next_issue.parse_deps(10, "no deps in the body") == set()


def test_owner_comment_adds_dependency(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    owner = next_issue.REPO.split("/")[0]
    _with_comments(
        monkeypatch,
        next_issue,
        [_comment("stranger", "Depends on: #7"), _comment(owner, "Depends on: #8")],
    )
    assert next_issue.parse_deps(10, "no deps in the body") == {8}


def test_allowed_authors_default_to_the_owner(next_issue: ModuleType) -> None:
    assert (next_issue.REPO.split("/")[0],) == next_issue.ALLOWED_DEP_AUTHORS


def test_comment_without_an_author_is_ignored(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _with_comments(monkeypatch, next_issue, [{"body": "Depends on: #7"}])
    assert next_issue.parse_deps(10, "") == set()


def test_body_lines_still_count(next_issue: ModuleType) -> None:
    assert next_issue.parse_deps(10, "Depends on: #3") == {3}
    assert next_issue.parse_deps(10, "## Depends on\n- #4\n## Spec") == {4}
