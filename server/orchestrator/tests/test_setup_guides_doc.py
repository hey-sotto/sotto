# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the phase-by-phase setup guide stays true to the roadmap.

`docs/setup.md` is the operator's build-order map for issue #59: it walks a
self-hoster through standing SOTTO up one roadmap phase at a time, so the setup
order mirrors the build order and each phase leaves something working. A guide
that names a phase the published roadmap has renamed, points at a moved setup
doc, or links a spec that no longer exists sends a self-hoster down a dead path,
so this test pins the prose to its sources: every roadmap phase in the design
page must appear as a section, every sibling guide and spec it points at must
exist on disk, and the design page must link the guide so it is discoverable.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as `test_quickstart_doc.py` and `test_architecture_doc.py`, though it
governs a repository-level doc.
"""

from __future__ import annotations

import re
from html import unescape
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SETUP = REPO_ROOT / "docs" / "setup.md"
INDEX = REPO_ROOT / "docs" / "index.html"


@pytest.fixture(scope="module")
def setup() -> str:
    return SETUP.read_text()


def test_setup_guide_exists() -> None:
    assert SETUP.is_file(), "docs/setup.md must exist"


def _roadmap_phases() -> list[tuple[int, str]]:
    """The (number, title) of every phase card in the published roadmap.

    Parsed from `docs/index.html` so the guide's phases cannot drift from the
    roadmap it claims to match; HTML entities (for example ``&amp;``) are
    unescaped to their plain-text form.
    """
    pattern = r'<div class="pn">(\d+)</div><div><h4>(.*?)</h4>'
    phases = [(int(n), unescape(title)) for n, title in re.findall(pattern, INDEX.read_text())]
    assert len(phases) == 7, "expected the seven roadmap phases (0 through 6) in index.html"
    return phases


def test_every_roadmap_phase_is_a_section() -> None:
    # The guide must carry one section per roadmap phase, titled exactly as the
    # design page titles it, so setup order and build order cannot diverge.
    text = SETUP.read_text()
    for number, title in _roadmap_phases():
        needle = f"Phase {number}: {title}"
        assert needle in text, f"setup guide must have a section for '{needle}'"


# Every sibling guide the phase walkthrough hands a reader off to, as a
# (mention, repo_relpath) pair. Links are written doc-relative (setup.md lives in
# docs/), so each is named by bare filename while its existence is checked under
# docs/. A rename that strands the handoff fails here.
REFERENCED_DOCS = [
    ("bootstrap.md", "docs/bootstrap.md"),
    ("quickstart.md", "docs/quickstart.md"),
    ("networking.md", "docs/networking.md"),
    ("architecture.md", "docs/architecture.md"),
]


@pytest.mark.parametrize("mention,relpath", REFERENCED_DOCS)
def test_referenced_docs_are_named_and_exist(setup: str, mention: str, relpath: str) -> None:
    assert mention in setup, f"setup guide must reference {mention}"
    assert (REPO_ROOT / relpath).exists(), f"referenced doc {relpath} does not exist"


# Every spec the guide points a reader to for interface detail, per phase. The
# guide is orientation, not contract, so it must send readers to these for the
# real thing; a spec that moves fails here rather than silently 404ing.
REFERENCED_SPECS = [
    ("specs/transport.md", "docs/specs/transport.md"),
    ("specs/config-and-secrets.md", "docs/specs/config-and-secrets.md"),
    ("specs/api.md", "docs/specs/api.md"),
    ("specs/sync.md", "docs/specs/sync.md"),
    ("specs/audio.md", "docs/specs/audio.md"),
    ("specs/tools.md", "docs/specs/tools.md"),
    ("specs/memory.md", "docs/specs/memory.md"),
]


@pytest.mark.parametrize("mention,relpath", REFERENCED_SPECS)
def test_referenced_specs_are_named_and_exist(setup: str, mention: str, relpath: str) -> None:
    assert mention in setup, f"setup guide must reference {mention}"
    assert (REPO_ROOT / relpath).exists(), f"referenced spec {relpath} does not exist"


# The repo artifacts a self-hoster actually builds or runs, phase by phase. Named
# so a directory rename cannot leave the guide pointing at nothing.
REFERENCED_PATHS = [
    ("sidecar", "sidecar"),
    ("server/orchestrator", "server/orchestrator"),
    ("app", "app"),
    ("mac-app", "mac-app"),
    ("server/tts", "server/tts"),
    ("server/stt", "server/stt"),
]


@pytest.mark.parametrize("mention,relpath", REFERENCED_PATHS)
def test_referenced_paths_are_named_and_exist(setup: str, mention: str, relpath: str) -> None:
    assert mention in setup, f"setup guide must reference {mention}"
    assert (REPO_ROOT / relpath).exists(), f"referenced path {relpath} does not exist"


def test_build_order_thesis_is_stated(setup: str) -> None:
    # The guide inherits the roadmap's load-bearing promise: every phase leaves
    # something working, so a self-hoster can stop at any phase and still have a
    # usable system. That framing is why the setup is phased at all.
    assert "leaves something working" in setup


def test_phase_zero_is_the_prerequisite(setup: str) -> None:
    # Phase 0 (the link) is the gate: nothing else works until it does, and the
    # guide must say so and hand off to the bootstrap smoke test.
    assert "bootstrap.md" in setup
    assert "iroh" in setup


def test_design_page_links_the_guide() -> None:
    # A guide no one can find is not an entry point; the published design page
    # must link it, the same discoverability guarantee architecture.md has.
    assert re.search(r'href="[^"]*setup\.md"', INDEX.read_text()), (
        "docs/index.html must link to setup.md"
    )


def test_no_em_dashes(setup: str) -> None:
    # Project prose rule (CLAUDE.md): no em dashes anywhere.
    assert "—" not in setup
