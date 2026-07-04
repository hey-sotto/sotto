# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the docs site builds, validates, and publishes from CI.

Issue #61 automates the docs build and publish. Until now the site was served by
GitHub Pages straight off the `docs/` tree in a legacy branch deployment with no
gate: a broken link or a missing `CNAME` reached the live custom domain before
anyone noticed. This pins the new pipeline. `scripts/build_docs.py` is the build:
it validates the site (required root files present, every relative link on the
published HTML resolves) and, given `--out`, assembles the deployable artifact.
`.github/workflows/docs.yml` is the publish: it runs that build on every pull
request and deploys the artifact to Pages via the official actions on a push to
`main`, so the site the custom domain serves is one CI validated.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as `test_contributing_doc.py` and `test_setup_guides_doc.py`, though
it governs repository-level build tooling rather than the orchestrator itself.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS_DIR = REPO_ROOT / "docs"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_docs.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "docs.yml"


def _load_build_docs():
    """Load scripts/build_docs.py as a module without adding it to sys.path."""
    spec = importlib.util.spec_from_file_location("build_docs", BUILD_SCRIPT)
    assert spec and spec.loader, "scripts/build_docs.py must be importable"
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_docs"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def build_docs():
    return _load_build_docs()


# --- the build: validation ------------------------------------------------


def test_real_docs_validate_clean(build_docs) -> None:
    # The site currently on disk must be publishable: no missing root files, no
    # broken links on the landing page. If this fails, the site is broken, not
    # the test.
    assert build_docs.validate(DOCS_DIR) == []


def test_relative_links_skips_external_and_anchors(build_docs) -> None:
    html = (
        '<a href="setup.md#config">s</a>'
        '<a href="#top">t</a>'
        '<a href="https://example.com">x</a>'
        '<link href="//fonts.example/css">'
        '<a href="mailto:a@b.c">m</a>'
        '<img src="specs/diagram.svg?v=2">'
    )
    assert build_docs.relative_links(html) == ["setup.md", "specs/diagram.svg"]


def test_relative_links_skips_root_absolute_paths(build_docs) -> None:
    # A "/rooted" link is absolute against the site root on the live domain, not
    # a path on disk under docs/, so the on-disk checker must not resolve it and
    # spuriously flag it as broken.
    assert build_docs.relative_links('<a href="/setup/">s</a>') == []


def test_relative_links_handles_single_quoted_attributes(build_docs) -> None:
    # HTML allows single-quoted attributes; the checker must see those links too
    # so a broken single-quoted target cannot slip through validation.
    assert build_docs.relative_links("<a href='gone.md'>g</a>") == ["gone.md"]


def test_missing_required_root_file_is_reported(build_docs, tmp_path: Path) -> None:
    site = tmp_path / "docs"
    site.mkdir()
    (site / "index.html").write_text("<html></html>", encoding="utf-8")
    # No CNAME, no .nojekyll.
    problems = build_docs.validate(site)
    assert any("CNAME" in p for p in problems)
    assert any(".nojekyll" in p for p in problems)


def test_broken_link_is_reported(build_docs, tmp_path: Path) -> None:
    site = tmp_path / "docs"
    site.mkdir()
    for name in ("CNAME", ".nojekyll"):
        (site / name).write_text("", encoding="utf-8")
    (site / "index.html").write_text(
        '<a href="gone.md">dead</a><a href="there.md">ok</a>',
        encoding="utf-8",
    )
    (site / "there.md").write_text("here", encoding="utf-8")
    problems = build_docs.validate(site)
    assert any("gone.md" in p for p in problems)
    assert not any("there.md" in p for p in problems)


# --- the build: assembly --------------------------------------------------


def test_assemble_produces_deployable_site(build_docs, tmp_path: Path) -> None:
    out = tmp_path / "_site"
    build_docs.assemble(DOCS_DIR, out)
    # The root files Pages needs for the custom domain and to skip Jekyll.
    assert (out / "index.html").is_file()
    assert (out / "CNAME").is_file()
    assert (out / ".nojekyll").is_file()
    # The tree is copied, not just the top level.
    assert (out / "specs").is_dir()


def test_assemble_replaces_stale_output(build_docs, tmp_path: Path) -> None:
    out = tmp_path / "_site"
    out.mkdir()
    stale = out / "stale.txt"
    stale.write_text("old", encoding="utf-8")
    build_docs.assemble(DOCS_DIR, out)
    assert not stale.exists(), "a prior build's files must not survive into the artifact"


def test_main_out_writes_site_and_returns_zero(build_docs, tmp_path: Path) -> None:
    out = tmp_path / "_site"
    rc = build_docs.main(["--out", str(out)])
    assert rc == 0
    assert (out / "index.html").is_file()


def test_main_fails_on_invalid_docs(build_docs, tmp_path: Path) -> None:
    site = tmp_path / "docs"
    site.mkdir()
    (site / "index.html").write_text("<html></html>", encoding="utf-8")
    rc = build_docs.main(["--docs", str(site)])
    assert rc == 1


# --- the publish: workflow contract ---------------------------------------


@pytest.fixture(scope="module")
def workflow() -> dict:
    assert WORKFLOW.is_file(), ".github/workflows/docs.yml must exist"
    return yaml.safe_load(WORKFLOW.read_text())


def test_workflow_runs_on_pull_request_and_main_push(workflow: dict) -> None:
    # YAML parses the bare `on:` key as the boolean True.
    triggers = workflow[True]
    assert "pull_request" in triggers, "the build must gate pull requests"
    assert "main" in triggers["push"]["branches"], "a push to main must publish"


def test_workflow_grants_pages_deploy_permissions(workflow: dict) -> None:
    # The official deploy path needs write access to Pages and an OIDC token.
    # Least privilege: those grants live on the deploy job, not the whole
    # workflow, so the build job keeps read-only.
    assert workflow["permissions"] == {"contents": "read"}
    deploy_perms = {
        job_name: job["permissions"]
        for job_name, job in workflow["jobs"].items()
        if "permissions" in job
    }
    assert any(
        perms.get("pages") == "write" and perms.get("id-token") == "write"
        for perms in deploy_perms.values()
    ), "the deploy job must request pages:write and id-token:write"


def test_workflow_uses_official_pages_actions(workflow: dict) -> None:
    text = WORKFLOW.read_text()
    assert "actions/upload-pages-artifact" in text, "the build must upload the artifact"
    assert "actions/deploy-pages" in text, "the publish must use the official deploy action"
    assert "scripts/build_docs.py" in text, "CI must run the same build script tests pin"


def test_deploy_is_gated_to_main(workflow: dict) -> None:
    # A push to a milestone integration branch must not publish to the live site;
    # only the default branch deploys. The deploy job carries that guard.
    deploy_jobs = [
        job
        for job in workflow["jobs"].values()
        if any("deploy-pages" in str(step.get("uses", "")) for step in job.get("steps", []))
    ]
    assert deploy_jobs, "there must be a job that runs actions/deploy-pages"
    for job in deploy_jobs:
        assert "refs/heads/main" in job.get("if", ""), (
            "the deploy job must be gated to refs/heads/main"
        )
