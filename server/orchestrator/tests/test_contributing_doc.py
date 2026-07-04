# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the site's contributing and governance page stays honest.

`docs/contributing.md` surfaces SOTTO's governance on the published site for
issue #60: how to contribute, how to report a security issue privately, and what
the AGPL-3.0 license means for someone self-hosting or redistributing. The
canonical files (`CONTRIBUTING.md`, `SECURITY.md`, `LICENSE`) live at the repo
root and are not served by GitHub Pages, so the site page is the orientation that
points at them; a page that names a file the repo no longer carries, or drops the
network-use clause that is the whole point of the AGPL over the plain GPL, sends a
contributor down a wrong path. This test pins the prose to its sources: every
governance file it points at must exist, the three required areas must each be a
heading, the AGPL network clause must be explained, and the design page must link
the guide so it is discoverable.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as `test_architecture_doc.py` and `test_setup_guides_doc.py`, though
it governs a repository-level doc.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRIBUTING = REPO_ROOT / "docs" / "contributing.md"
INDEX = REPO_ROOT / "docs" / "index.html"


@pytest.fixture(scope="module")
def contributing() -> str:
    return CONTRIBUTING.read_text()


def test_contributing_page_exists() -> None:
    assert CONTRIBUTING.is_file(), "docs/contributing.md must exist"


# The three areas the issue names, each as a markdown heading (any level) so the
# page keeps its shape as a contribute / report / license triptych.
REQUIRED_HEADINGS = [
    "How to contribute",
    "Reporting a security issue",
    "The license: AGPL-3.0",
]


@pytest.mark.parametrize("heading", REQUIRED_HEADINGS)
def test_required_headings_present(contributing: str, heading: str) -> None:
    pattern = rf"^#+[ \t]+{re.escape(heading)}[ \t]*$"
    assert re.search(pattern, contributing, re.MULTILINE), f"missing heading: {heading}"


# Every governance file the page hands a reader off to, as a (mention, relpath)
# pair. The canonical files live at the repo root (not on the published site), so
# the page links them by name and this test checks each still exists on disk. A
# rename that strands the handoff fails here.
REFERENCED_FILES = [
    ("CONTRIBUTING.md", "CONTRIBUTING.md"),
    ("SECURITY.md", "SECURITY.md"),
    ("CODE_OF_CONDUCT.md", "CODE_OF_CONDUCT.md"),
    ("LICENSE", "LICENSE"),
    ("specs/threat-model.md", "docs/specs/threat-model.md"),
    ("architecture.md", "docs/architecture.md"),
    ("setup.md", "docs/setup.md"),
]


@pytest.mark.parametrize("mention,relpath", REFERENCED_FILES)
def test_referenced_files_are_named_and_exist(
    contributing: str, mention: str, relpath: str
) -> None:
    assert mention in contributing, f"contributing page must reference {mention}"
    assert (REPO_ROOT / relpath).exists(), f"referenced file {relpath} does not exist"


def test_component_gates_are_named(contributing: str) -> None:
    # The page must orient a contributor to the per-component gates CLAUDE.md
    # pins, not just gesture at "run the tests", so name the toolchains.
    for token in ["uv", "ruff", "pytest"]:
        assert token in contributing, f"contributing page must name the {token} gate"


def test_branch_and_commit_model_stated(contributing: str) -> None:
    # Never commit to main; work on feat/ branches; Conventional Commits. These
    # are load-bearing conventions a first contributor gets wrong without a nudge.
    assert "Conventional Commits" in contributing
    assert "main" in contributing


def test_security_reports_are_private(contributing: str) -> None:
    # The one rule that matters most: do not open a public issue for a
    # vulnerability; use the private advisory flow.
    lowered = contributing.lower()
    assert "advisor" in lowered, "must point at the private security advisory flow"
    assert "public" in lowered and "issue" in lowered


def test_agpl_network_clause_is_explained(contributing: str) -> None:
    # The AGPL's reason to exist over the plain GPL is the network-use clause
    # (Section 13): offering a modified version to users over a network triggers
    # the obligation to share source. A license note that omits it misleads.
    assert "AGPL-3.0" in contributing
    assert "copyleft" in contributing.lower()
    assert "network" in contributing.lower()
    assert "Section 13" in contributing or "section 13" in contributing


def test_self_hosting_imposes_no_obligation(contributing: str) -> None:
    # The reassurance a self-hoster needs: running SOTTO privately for yourself,
    # unmodified or modified, triggers no distribution obligation.
    assert "self-host" in contributing.lower() or "self host" in contributing.lower()


def test_design_page_links_the_guide() -> None:
    # A governance page no one can find is not an entry point; the published
    # design page must link it, the same discoverability guarantee the
    # architecture overview and setup guide have.
    assert re.search(r'href="[^"]*contributing\.md"', INDEX.read_text()), (
        "docs/index.html must link to contributing.md"
    )


def test_no_em_dashes(contributing: str) -> None:
    # Project prose rule (CLAUDE.md): no em dashes anywhere.
    assert "—" not in contributing
