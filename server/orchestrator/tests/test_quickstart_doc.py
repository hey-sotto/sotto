# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the full-stack quickstart stays true to the repository.

`docs/quickstart.md` is the operator entry point for issue #56: it takes a new
contributor from a clean machine to a running SOTTO stack. A quickstart that
references a renamed file, a stale model tag, or a command that no longer exists
is worse than none, so this test pins the doc to its sources of truth. If a path
moves, the entrypoint script is renamed, or the recommended model changes in
the packaged comparison, this test fails here (the required gate) rather than
sending a contributor down a dead path.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as `test_ci_workflow.py`, though it governs a repository-level doc.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from orchestrator.eval.packaged import load_comparison, recommended_tag

REPO_ROOT = Path(__file__).resolve().parents[3]
QUICKSTART = REPO_ROOT / "docs" / "quickstart.md"
ENV_EXAMPLE = REPO_ROOT / "server" / ".env.example"
PYPROJECT = REPO_ROOT / "server" / "orchestrator" / "pyproject.toml"


@pytest.fixture(scope="module")
def quickstart() -> str:
    return QUICKSTART.read_text()


def test_quickstart_exists() -> None:
    assert QUICKSTART.is_file(), "docs/quickstart.md must exist"


# Every repo artifact the quickstart drives a contributor to, as a
# (mention, repo_relpath) pair. The doc must contain `mention`, and `repo_relpath`
# must exist on disk, so a rename cannot silently strand the instructions. Links
# to sibling docs are written doc-relative (the quickstart lives in docs/), so
# they are mentioned by bare name while their existence is checked under docs/.
REFERENCED_PATHS = [
    ("server/.env.example", "server/.env.example"),
    ("server/docker-compose.yml", "server/docker-compose.yml"),
    ("deploy/compose.linux-nvidia.yml", "deploy/compose.linux-nvidia.yml"),
    ("server/orchestrator", "server/orchestrator"),
    ("sidecar", "sidecar"),
    ("mac-app", "mac-app"),
    ("bootstrap.md", "docs/bootstrap.md"),
    ("LICENSE", "LICENSE"),
]


@pytest.mark.parametrize("mention,relpath", REFERENCED_PATHS)
def test_referenced_paths_are_named_and_exist(quickstart: str, mention: str, relpath: str) -> None:
    assert mention in quickstart, f"quickstart must reference {mention}"
    assert (REPO_ROOT / relpath).exists(), f"referenced path {relpath} does not exist"


def test_orchestrator_entrypoint_matches_pyproject(quickstart: str) -> None:
    scripts = tomllib.loads(PYPROJECT.read_text())["project"]["scripts"]
    assert "sotto-orchestrator" in scripts, "pyproject must define the sotto-orchestrator script"
    assert "sotto-orchestrator" in quickstart, "quickstart must name the real entrypoint"


def _env_value(name: str) -> str:
    match = re.search(rf"^{name}=(\S+)", ENV_EXAMPLE.read_text(), re.MULTILINE)
    assert match, f"{name} must be set in server/.env.example"
    return match.group(1)


@pytest.mark.parametrize("var", ["SOTTO_EMBED_MODEL"])
def test_model_tags_match_env_example(quickstart: str, var: str) -> None:
    tag = _env_value(var)
    assert tag in quickstart, f"quickstart must pull the {var} tag {tag} from .env.example"


def test_quickstart_pulls_the_recommended_model(quickstart: str) -> None:
    assert f"ollama pull {recommended_tag(load_comparison())}" in quickstart


def test_both_deploy_paths_are_documented(quickstart: str) -> None:
    # The two-path split (Mac-friendly vs Linux/NVIDIA) is the core of the story.
    assert "docker compose" in quickstart
    assert "server/docker-compose.yml" in quickstart
    assert "deploy/compose.linux-nvidia.yml" in quickstart


def test_verification_step_is_present(quickstart: str) -> None:
    # A quickstart that never shows the stack answering is not a quickstart.
    assert "/health" in quickstart
    assert "/v1/chat/completions" in quickstart


def test_completion_example_uses_a_client_alias(quickstart: str) -> None:
    # The chat surface accepts the client-facing aliases from the router
    # (sotto-fast / sotto-quality / sotto-auto / sotto-local), never a raw
    # backend tag; sending `gemma4:26b` as the request model returns 404. Pin the
    # verification example to a valid alias so it cannot regress to a dead command.
    assert '"model": "sotto-fast"' in quickstart


def test_no_em_dashes(quickstart: str) -> None:
    # Project prose rule (CLAUDE.md): no em dashes anywhere.
    assert "—" not in quickstart
