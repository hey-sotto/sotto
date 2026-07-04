# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the architecture overview stays true to the repository.

`docs/architecture.md` is the contributor's map of the whole system for issue
#58: it explains the transport, the orchestrator, the models, and the speech
pipeline, and points at the `docs/specs/*.md` contracts that are the source of
truth for interface detail. An overview that names a renamed module, a spec that
has moved, or a model alias the router no longer serves sends a new contributor
down a dead path, so this test pins the prose to its sources: every referenced
spec must exist on disk, every named orchestrator module must exist, and every
model alias the doc advertises must be one the `ModelRouter` actually resolves.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as `test_quickstart_doc.py`, though it governs a repository-level doc.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
ARCHITECTURE = REPO_ROOT / "docs" / "architecture.md"
ROUTER = REPO_ROOT / "server" / "orchestrator" / "src" / "orchestrator" / "model" / "router.py"
INDEX = REPO_ROOT / "docs" / "index.html"


@pytest.fixture(scope="module")
def architecture() -> str:
    return ARCHITECTURE.read_text()


def test_architecture_exists() -> None:
    assert ARCHITECTURE.is_file(), "docs/architecture.md must exist"


# The four subsystems the issue names, plus the framing sections. Each must
# appear as a markdown heading (any level) so the overview keeps its shape.
REQUIRED_HEADINGS = [
    "Two trusted devices, one link",
    "The transport: iroh",
    "The orchestrator",
    "The models",
    "Speech: transcription and synthesis",
    "A turn, end to end",
]


@pytest.mark.parametrize("heading", REQUIRED_HEADINGS)
def test_required_headings_present(architecture: str, heading: str) -> None:
    pattern = rf"^#+[ \t]+{re.escape(heading)}[ \t]*$"
    assert re.search(pattern, architecture, re.MULTILINE), f"missing heading: {heading}"


# Every spec the overview points a reader to, as a (mention, repo_relpath) pair.
# Links are written doc-relative (architecture.md lives in docs/), so the doc
# names them as `specs/<file>` while their existence is checked under docs/.
REFERENCED_SPECS = [
    ("specs/transport.md", "docs/specs/transport.md"),
    ("specs/agent-loop.md", "docs/specs/agent-loop.md"),
    ("specs/api.md", "docs/specs/api.md"),
    ("specs/data-and-rest.md", "docs/specs/data-and-rest.md"),
    ("specs/audio.md", "docs/specs/audio.md"),
    ("specs/latency-budgets.md", "docs/specs/latency-budgets.md"),
    ("specs/tools.md", "docs/specs/tools.md"),
    ("specs/memory.md", "docs/specs/memory.md"),
    ("specs/config-and-secrets.md", "docs/specs/config-and-secrets.md"),
    ("specs/sync.md", "docs/specs/sync.md"),
    ("specs/testing.md", "docs/specs/testing.md"),
]


@pytest.mark.parametrize("mention,relpath", REFERENCED_SPECS)
def test_referenced_specs_are_named_and_exist(
    architecture: str, mention: str, relpath: str
) -> None:
    assert mention in architecture, f"architecture overview must reference {mention}"
    assert (REPO_ROOT / relpath).exists(), f"referenced spec {relpath} does not exist"


# The orchestrator modules the overview walks a reader through. CLAUDE.md pins
# these boundaries (thin HTTP layer, agent loop, model client, store, tools), so
# a rename that strands the prose fails here.
ORCHESTRATOR_MODULES = [
    ("agent.py", "server/orchestrator/src/orchestrator/agent.py"),
    ("sse.py", "server/orchestrator/src/orchestrator/sse.py"),
    ("store.py", "server/orchestrator/src/orchestrator/store.py"),
    ("tools.py", "server/orchestrator/src/orchestrator/tools.py"),
    ("config.py", "server/orchestrator/src/orchestrator/config.py"),
    ("errors.py", "server/orchestrator/src/orchestrator/errors.py"),
]


@pytest.mark.parametrize("mention,relpath", ORCHESTRATOR_MODULES)
def test_orchestrator_modules_named_and_exist(
    architecture: str, mention: str, relpath: str
) -> None:
    assert mention in architecture, f"architecture overview must name {mention}"
    assert (REPO_ROOT / relpath).exists(), f"named module {relpath} does not exist"


def _router_aliases() -> set[str]:
    """The client-facing model aliases the router advertises."""
    text = ROUTER.read_text()
    return set(re.findall(r'"(sotto-[a-z]+)"', text))


def test_model_aliases_match_the_router(architecture: str) -> None:
    # The overview must describe the same client-facing aliases the router
    # resolves, never a raw backend tag, so the two cannot drift apart.
    aliases = _router_aliases()
    assert {"sotto-fast", "sotto-quality", "sotto-auto", "sotto-local"} <= aliases
    for alias in aliases:
        assert alias in architecture, f"architecture overview must name the {alias} alias"


@pytest.mark.parametrize("tier", ["26B", "31B", "E4B"])
def test_model_tiers_are_described(architecture: str, tier: str) -> None:
    # The three points on the latency/quality dial the design settles on.
    assert tier in architecture, f"architecture overview must describe the {tier} tier"


@pytest.mark.parametrize("model", ["Parakeet", "whisper.cpp", "Kokoro"])
def test_speech_models_named(architecture: str, model: str) -> None:
    assert model in architecture, f"architecture overview must name the speech model {model}"


def test_streaming_tts_trick_is_explained(architecture: str) -> None:
    # The one load-bearing latency trick: TTS streams sentence by sentence so the
    # first words are audible while the model is still generating.
    assert "stream" in architecture.lower()
    assert "sentence" in architecture.lower()


def test_transport_essentials_named(architecture: str) -> None:
    # Dial-by-key, the Rust sidecar boundary, and the ciphertext-only relay.
    assert "iroh" in architecture
    assert "sidecar" in architecture
    assert "relay" in architecture
    assert "public key" in architecture.lower() or "NodeId" in architecture


def test_design_page_links_the_overview() -> None:
    # An overview no one can find is not an entry point; the published design
    # page must link it, the same discoverability guarantee networking.md has.
    assert re.search(r'href="[^"]*architecture\.md"', INDEX.read_text()), (
        "docs/index.html must link to architecture.md"
    )


def test_no_em_dashes(architecture: str) -> None:
    # Project prose rule (CLAUDE.md): no em dashes anywhere.
    assert "—" not in architecture
