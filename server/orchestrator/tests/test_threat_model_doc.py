# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Content and link-integrity checks for ``docs/specs/threat-model.md`` (issue #50).

The threat model is security prose, but its completeness is machine-checkable: it
must enumerate the assets, the trust boundaries, the adversaries, and the
default-deny posture axis by axis, and it must not contradict the locked design
decisions (iroh public-key allowlist, relay forwards ciphertext only, tools off
by default, ephemeral audio, no public endpoint by default). Every spec link and
repo path it cites must resolve to a real file. These assertions reach a
deterministic pass/fail verdict on ``ubuntu-latest`` with no GPU, microphone,
phone, or human judgment, so the whole file is ``test:ci`` (docs/specs/testing.md
section 1).

Governing sources: docs/index.html section 16 (Security and privacy posture),
docs/specs/transport.md (iroh, sidecar socket, relay, allowlist), and
docs/specs/tools.md (two-tier exposure, risk tiers, per-use confirmation).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DOCS_DIR = _REPO_ROOT / "docs"
_THREAT_MODEL = _DOCS_DIR / "specs" / "threat-model.md"

_REPO_DIRS = ("app/", "server/", "mac-app/", "sidecar/", "deploy/", "docs/")

# Top-level sections the threat model must contain, as ``## <n>. <keyword>``
# headings. The keyword must appear in the heading text (case-insensitive).
_REQUIRED_SECTIONS = (
    "assets",
    "trust boundaries",
    "adversaries",
    "default-deny posture",
    "attack surface",
    "non-goals",
    "residual risks",
    "governing specs",
)

# The default-deny section must break the posture down by axis. Each keyword must
# head a ``###`` subsection inside the default-deny section (section 4).
_DEFAULT_DENY_AXES = (
    "tools",  # off by default, two-tier exposure
    "network",  # no public endpoint by default, loopback bind
    "authentication",  # allowlist, not reachability
    "audio",  # ephemeral
    "confirmation",  # high-risk tools ask every time
    "elevated",  # Shizuku, no root, verified boot
    "secrets",  # referenced by path, 0600, never committed
    "phone",  # compartmentalized scopes
)

# Substantive claims that must be stated verbatim (case-insensitive), each one a
# locked decision the threat model may not silently drop or contradict.
_REQUIRED_CLAIMS = (
    "off by default",
    "no public endpoint",
    "loopback",
    "allowlist",
    "ciphertext only",
    "ephemeral",
    "per-use confirmation",
    "0600",
    "shizuku",
    "verified boot",
    "contact scopes",
    "nodeid",
)

# Specs the threat model must cross-reference so a reader can trace each control
# to its enforcing contract.
_GOVERNING_SPECS = (
    "docs/specs/transport.md",
    "docs/specs/tools.md",
    "docs/specs/config-and-secrets.md",
    "docs/specs/audio.md",
)


@pytest.fixture(scope="module")
def threat_text() -> str:
    """Return the threat model's text, failing loudly if it is missing."""
    assert _THREAT_MODEL.is_file(), f"missing threat model: {_THREAT_MODEL}"
    return _THREAT_MODEL.read_text(encoding="utf-8")


def _section_blocks(text: str) -> dict[int, str]:
    """Split the doc into ``{section number: heading + body}`` blocks."""
    blocks: dict[int, str] = {}
    matches = list(re.finditer(r"^## (\d+)\.\s.*$", text, re.MULTILINE))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        blocks[int(match.group(1))] = text[match.start() : end]
    return blocks


def test_threat_model_exists() -> None:
    assert _THREAT_MODEL.is_file(), f"docs/specs/threat-model.md must exist at {_THREAT_MODEL}"


def test_has_all_required_sections(threat_text: str) -> None:
    headings = "\n".join(
        line for line in threat_text.splitlines() if line.startswith("## ")
    ).lower()
    for keyword in _REQUIRED_SECTIONS:
        assert keyword in headings, f"threat model is missing a '## ...{keyword}...' section"


def test_default_deny_broken_down_by_axis(threat_text: str) -> None:
    blocks = _section_blocks(threat_text)
    default_deny = next(
        (
            body
            for body in blocks.values()
            if "default-deny posture" in body.splitlines()[0].lower()
        ),
        None,
    )
    assert default_deny is not None, "could not locate the default-deny posture section"
    subheadings = "\n".join(
        line for line in default_deny.splitlines() if line.startswith("### ")
    ).lower()
    for axis in _DEFAULT_DENY_AXES:
        assert axis in subheadings, f"default-deny section is missing the '{axis}' axis subsection"


def test_states_required_claims(threat_text: str) -> None:
    haystack = threat_text.lower()
    for claim in _REQUIRED_CLAIMS:
        assert claim in haystack, f"threat model does not state the required claim {claim!r}"


def test_relay_is_an_untrusted_forwarder(threat_text: str) -> None:
    # The relay only ever forwards ciphertext; it is explicitly not a trusted party.
    haystack = threat_text.lower()
    assert "ciphertext only" in haystack, "must state the relay forwards ciphertext only"
    assert "relay" in haystack


def test_reachable_is_not_trusted(threat_text: str) -> None:
    # Authentication is by NodeId allowlist, so network reachability never implies
    # trust. Match the normative statement itself ("Reachability is not trust"),
    # tolerating the noun form and a line wrap between the two words, not just the
    # incidental "reachable-is-not-trusted" compound in the cross-reference list.
    assert re.search(r"reachab\w+[^.]*\btrust", threat_text, re.IGNORECASE | re.DOTALL), (
        "threat model must state that reachability does not imply trust"
    )


def test_no_third_party_ai_provider(threat_text: str) -> None:
    # The whole point: no third-party AI provider sees the audio, text, or intent.
    assert re.search(
        r"third[- ]party[^\n]*(audio|text|intent|provider)", threat_text, re.IGNORECASE
    ), "threat model must assert no third-party AI provider sees the data"


def test_cross_references_governing_specs(threat_text: str) -> None:
    for spec in _GOVERNING_SPECS:
        # Accept both the repo-relative and the docs-relative citation forms.
        bare = spec.removeprefix("docs/")
        assert spec in threat_text or bare in threat_text, (
            f"threat model must cross-reference {spec}"
        )


def test_contains_no_em_dash(threat_text: str) -> None:
    # Prose policy (CLAUDE.md): no em dashes anywhere.
    assert "—" not in threat_text, "docs/specs/threat-model.md contains an em dash (U+2014)"


def _cited_relative_paths(text: str) -> set[str]:
    """Collect every repo-relative path the doc cites: markdown link targets,
    inline ``docs/specs/*.md`` references, and backticked repo-source paths under a
    known top-level directory. Runtime paths, placeholders, and absolute URLs are
    deliberately excluded."""
    cited: set[str] = set()
    for target in re.findall(r"\]\(([^)]+)\)", text):
        target = target.strip()
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        cited.add(target.split("#", 1)[0])
    cited.update(re.findall(r"docs/specs/[\w-]+\.md", text))
    for token in re.findall(r"`([^`]+)`", text):
        token = token.strip()
        if "<" in token or ">" in token:
            continue  # a runtime template such as `<state-dir>/node.key`
        if token.startswith(_REPO_DIRS):
            cited.add(token.rstrip("/."))
    return {path for path in cited if path}


def test_cited_paths_resolve(threat_text: str) -> None:
    for path in _cited_relative_paths(threat_text):
        candidates = (_DOCS_DIR / path, _REPO_ROOT / path)
        assert any(candidate.exists() for candidate in candidates), (
            f"cited path does not resolve to a real file: {path}"
        )
