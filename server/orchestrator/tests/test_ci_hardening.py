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
GOLDEN_PATH = WORKFLOWS / "golden-path-phase5.yml"
NEXT_ISSUE = REPO_ROOT / "automation" / "next_issue.py"

_USES = re.compile(r"""^\s*(?:-\s+)?uses:\s*["']?([^\s"']+)["']?""", re.MULTILINE)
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


def test_golden_path_workflow_never_publishes_attestations() -> None:
    """The golden path builds through compose; a later build-push-action must opt out too."""
    text = GOLDEN_PATH.read_text()
    if "build-push-action" in text:
        for step in yaml.safe_load(text)["jobs"]["golden-path"]["steps"]:
            if "build-push-action" in step.get("uses", ""):
                assert step["with"]["provenance"] is False
                assert step["with"]["sbom"] is False


def test_quoted_pinned_ref_is_not_flagged() -> None:
    sha = "a" * 40
    refs = _USES.findall(f"  - uses: \"x/y@{sha}\" # v1\n  - uses: 'p/q@{sha}'\n")
    assert refs == [f"x/y@{sha}", f"p/q@{sha}"]
    assert all(_PINNED.match(r) for r in refs)


def test_quoted_unpinned_ref_is_flagged() -> None:
    (ref,) = _USES.findall('  - uses: "x/y@v1"\n')
    assert not _PINNED.match(ref)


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
    _fresh(next_issue, monkeypatch)
    monkeypatch.setenv("SOTTO_DEP_AUTHORS", "maintainer")
    _with_comments(monkeypatch, next_issue, [_comment("stranger", "Depends on: #7")])
    assert next_issue.parse_deps(10, "no deps in the body") == set()


def _fresh(next_issue: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOTTO_DEP_AUTHORS", raising=False)
    next_issue._reset_dep_authors()


def test_env_var_sets_the_allowed_authors(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _fresh(next_issue, monkeypatch)
    monkeypatch.setenv("SOTTO_DEP_AUTHORS", "alice, Bob ,")
    monkeypatch.setattr(next_issue, "_gh_json", lambda args: pytest.fail("no network"))
    assert next_issue.allowed_dep_authors() == {"alice", "bob"}


def test_authors_resolve_from_gh_user_and_write_collaborators(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _fresh(next_issue, monkeypatch)

    def fake(args: list[str]) -> Any:
        if args == ["api", "user"]:
            return {"login": "Me"}
        assert "collaborators" in args[1]
        return [
            {"login": "Writer", "permissions": {"push": True}},
            {"login": "reader", "permissions": {"push": False}},
        ]

    monkeypatch.setattr(next_issue, "_gh_json", fake)
    assert next_issue.allowed_dep_authors() == {"me", "writer"}


def test_authors_fall_back_to_the_owner_when_gh_fails(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _fresh(next_issue, monkeypatch)

    def boom(args: list[str]) -> Any:
        raise RuntimeError("offline")

    monkeypatch.setattr(next_issue, "_gh_json", boom)
    assert next_issue.allowed_dep_authors() == {next_issue.REPO.split("/")[0].lower()}


def test_empty_set_ignores_comments_and_warns_once(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    _fresh(next_issue, monkeypatch)
    monkeypatch.setenv("SOTTO_DEP_AUTHORS", " , ")
    _with_comments(monkeypatch, next_issue, [_comment("anyone", "Depends on: #7")])
    assert next_issue.parse_deps(10, "") == set()
    assert next_issue.parse_deps(11, "") == set()
    assert capsys.readouterr().err.count("warning") == 1


def test_owner_comment_adds_dependency(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _fresh(next_issue, monkeypatch)
    owner = next_issue.REPO.split("/")[0]
    monkeypatch.setenv("SOTTO_DEP_AUTHORS", owner)
    _with_comments(
        monkeypatch,
        next_issue,
        [_comment("stranger", "Depends on: #7"), _comment(owner.upper(), "Depends on: #8")],
    )
    assert next_issue.parse_deps(10, "no deps in the body") == {8}


def test_no_network_at_import(next_issue: ModuleType) -> None:
    assert next_issue._dep_authors_cache is None


def test_comment_without_an_author_is_ignored(
    monkeypatch: pytest.MonkeyPatch, next_issue: ModuleType
) -> None:
    _fresh(next_issue, monkeypatch)
    monkeypatch.setenv("SOTTO_DEP_AUTHORS", "maintainer")
    _with_comments(monkeypatch, next_issue, [{"body": "Depends on: #7"}])
    assert next_issue.parse_deps(10, "") == set()


def test_body_lines_still_count(next_issue: ModuleType) -> None:
    assert next_issue.parse_deps(10, "Depends on: #3") == {3}
    assert next_issue.parse_deps(10, "## Depends on\n- #4\n## Spec") == {4}
