# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Content and link-integrity checks for ``docs/bootstrap.md`` (issue #18).

The Phase 0 bootstrap guide is operator-facing prose, but its accuracy is
machine-checkable: it must quote the transport contract's exact invocations,
constants, and smoke-test steps, and every path and spec link it cites must
resolve to a real file. These assertions reach a deterministic pass/fail verdict
on ``ubuntu-latest`` with no GPU, microphone, phone, or human judgment, so the
whole file is ``test:ci`` (docs/specs/testing.md section 1).

Governing spec: docs/specs/transport.md sections 2 (process model and socket),
6 (relay policy), 9 (connectivity smoke test), and 10 (constants).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DOCS_DIR = _REPO_ROOT / "docs"
_BOOTSTRAP = _DOCS_DIR / "bootstrap.md"
_TRANSPORT_SPEC = _DOCS_DIR / "specs" / "transport.md"

# The eight numbered smoke-test steps from transport spec section 9.1, in order,
# each paired with a keyword that must appear in that step's own heading so the
# numbering maps to the right check (not merely somewhere in the document).
_SMOKE_STEPS = (
    "identity",
    "pairing",
    "allowlist",
    "tunnel",
    "streaming",
    "relay",
    "direct",
    "revocation",
)

# Steps that are required-green test:ci per section 9.2. Steps 6 and 7 are gated
# and are checked separately below.
_CI_STEPS = (1, 2, 3, 4, 5, 8)

# Constants the doc quotes, which must match the transport spec section 10 table
# (acceptance criterion 5). Each literal must appear in both the spec and the doc.
_QUOTED_CONSTANTS = (
    "sotto/data/1",  # data ALPN
    "sotto/pair/1",  # pairing ALPN
    "120",  # pairing window, seconds
    "10000",  # dial timeout, milliseconds
)

# Repo top-level directories (CLAUDE.md layout). A backticked token that starts
# with one of these is a repo-relative source citation and must resolve.
_REPO_DIRS = ("app/", "server/", "mac-app/", "sidecar/", "deploy/", "docs/")


@pytest.fixture(scope="module")
def bootstrap_text() -> str:
    """Return the bootstrap guide's text, failing loudly if it is missing."""
    assert _BOOTSTRAP.is_file(), f"missing operator guide: {_BOOTSTRAP}"
    return _BOOTSTRAP.read_text(encoding="utf-8")


def _step_blocks(text: str) -> dict[int, str]:
    """Split the runbook into ``{step number: heading + body}`` blocks."""
    blocks: dict[int, str] = {}
    matches = list(re.finditer(r"^### Step (\d+):.*$", text, re.MULTILINE))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        blocks[int(match.group(1))] = text[match.start() : end]
    return blocks


def test_bootstrap_doc_exists() -> None:
    assert _BOOTSTRAP.is_file(), f"docs/bootstrap.md must exist at {_BOOTSTRAP}"


def test_documents_both_sidecar_subcommands(bootstrap_text: str) -> None:
    assert "sotto-sidecar listen" in bootstrap_text
    assert "sotto-sidecar dial" in bootstrap_text


def test_documents_socket_defaults_and_loopback_target(bootstrap_text: str) -> None:
    # The exact default socket paths and permission from transport spec 2.2, and
    # the orchestrator loopback bridge target from section 1.
    assert "~/Library/Application Support/SOTTO/sidecar.sock" in bootstrap_text
    assert "/run/sotto/sidecar.sock" in bootstrap_text
    assert "0600" in bootstrap_text
    assert "127.0.0.1:8000" in bootstrap_text


def test_documents_relay_config_keys(bootstrap_text: str) -> None:
    # The copy-pasteable relay block must expose every contract TOML key (6.2).
    for key in ("[relay]", "mode", "url", "[connect]", "dial_timeout_ms", "prefer_direct"):
        assert key in bootstrap_text, f"relay config block is missing {key!r}"
    # And the three relay tradeoffs it must name.
    for tradeoff in ("default", "custom", "disabled"):
        assert tradeoff in bootstrap_text


def test_enumerates_all_eight_smoke_steps(bootstrap_text: str) -> None:
    blocks = _step_blocks(bootstrap_text)
    for number, keyword in enumerate(_SMOKE_STEPS, start=1):
        assert number in blocks, f"missing '### Step {number}' heading"
        heading = blocks[number].splitlines()[0].lower()
        assert keyword in heading, (
            f"step {number} heading does not mention {keyword!r}: {heading!r}"
        )


def test_labels_smoke_step_test_tiers(bootstrap_text: str) -> None:
    # Section 9.2: steps 1-5 and 8 are required-green test:ci; step 6 (relay) is
    # gated to manual/staging; step 7 (direct upgrade) is best-effort in CI and
    # xfail-allowed there, required in the manual/staging run.
    blocks = _step_blocks(bootstrap_text)
    heading = {n: block.splitlines()[0].lower() for n, block in blocks.items()}
    for number in _CI_STEPS:
        assert "test:ci" in heading[number], f"step {number} must be labeled test:ci"
    assert "test:ci" not in heading[6], "step 6 (relay) must not be labeled test:ci"
    assert "test:ci" not in heading[7], "step 7 (direct) must not be labeled test:ci"
    assert re.search(r"manual|staging", heading[6]), "step 6 must be gated to manual/staging"
    assert "xfail" in blocks[7].lower(), "step 7 must be marked xfail-allowed"
    assert "best-effort" in blocks[7].lower(), "step 7 must be marked best-effort in CI"


def test_quoted_constants_match_transport_spec(bootstrap_text: str) -> None:
    spec_text = _TRANSPORT_SPEC.read_text(encoding="utf-8")
    for literal in _QUOTED_CONSTANTS:
        assert literal in spec_text, f"{literal!r} not in transport spec section 10"
        assert literal in bootstrap_text, f"{literal!r} not quoted in bootstrap doc"
    # Protocol version 1 is named explicitly (the bare "1" is too generic to grep).
    assert re.search(r"protocol version[^\n]*\b1\b", bootstrap_text, re.IGNORECASE), (
        "bootstrap doc must state protocol version 1"
    )


def test_iroh_target_version_matches_spec(bootstrap_text: str) -> None:
    # The pinned iroh version is a spec-owned constant (section 10); the doc must
    # not drift from it. Extract it from the spec table rather than hard-coding.
    spec_text = _TRANSPORT_SPEC.read_text(encoding="utf-8")
    match = re.search(r"iroh target version \| ([\w.]+x)", spec_text)
    assert match, "could not read iroh target version from transport spec section 10"
    version = match.group(1)
    assert version in bootstrap_text, (
        f"bootstrap doc must pin the same iroh version as the spec ({version})"
    )


def test_contains_no_em_dash(bootstrap_text: str) -> None:
    # Prose policy (CLAUDE.md): no em dashes anywhere.
    assert "—" not in bootstrap_text, "docs/bootstrap.md contains an em dash (U+2014)"


def _cited_relative_paths(text: str) -> set[str]:
    """Collect every repo-relative path the doc cites: markdown link targets,
    inline ``docs/specs/*.md`` references, and backticked repo-source paths under a
    known top-level directory. Runtime paths (sockets, home dirs, ``<placeholder>``
    templates) and absolute URLs are deliberately excluded."""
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


def test_cited_paths_resolve(bootstrap_text: str) -> None:
    for path in _cited_relative_paths(bootstrap_text):
        # A link is resolved relative to the doc's own directory first, then the
        # repo root, so both "specs/transport.md" and "docs/specs/transport.md"
        # forms are accepted as long as the file (or directory) really exists.
        candidates = (_DOCS_DIR / path, _REPO_ROOT / path)
        assert any(candidate.exists() for candidate in candidates), (
            f"cited path does not resolve to a real file: {path}"
        )
