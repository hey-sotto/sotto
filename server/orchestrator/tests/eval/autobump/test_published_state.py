# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The published-state block in eval/CLAUDE.md is generated from comparison.json (#53)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.eval.autobump.pinsites import (
    BLOCK_END,
    BLOCK_START,
    render_published_state,
    replace_block,
)

EVAL_DIR = Path(__file__).resolve().parents[3] / "src" / "orchestrator" / "eval"
COMPARISON = EVAL_DIR.parents[2] / "eval" / "comparison" / "v1" / "comparison.json"
GUIDE = EVAL_DIR / "CLAUDE.md"


def _committed_block() -> str:
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index(BLOCK_START) + len(BLOCK_START)
    return text[start : text.index(BLOCK_END)]


def test_block_matches_committed_comparison():
    comparison = json.loads(COMPARISON.read_text(encoding="utf-8"))
    assert _committed_block() == render_published_state(comparison)


def test_render_uses_only_comparison_data():
    comparison = {
        "pinned_engine": "9.9.9",
        "recommended": "m:a",
        "rows": [
            {"model_tag": "m:a", "engine_version": "9.9.9"},
            {"model_tag": "m:b", "engine_version": "1.0.0"},
            {"model_tag": "m:c", "engine_version": "0.5.0"},
            {"model_tag": "m:d", "engine_version": "1.0.0"},
        ],
    }
    body = render_published_state(comparison)
    assert "4 models" in body
    assert "9.9.9" in body
    assert "`m:a`" in body
    assert "0.5.0" in body and "1.0.0" in body
    assert "`m:b`" not in body


def test_replace_block_roundtrip():
    text = f"before\n{BLOCK_START}\nold\n{BLOCK_END}\nafter\n"
    out = replace_block(text, "\nnew\n")
    assert out == f"before\n{BLOCK_START}\nnew\n{BLOCK_END}\nafter\n"
    assert replace_block(out, "\nnew\n") == out


@pytest.mark.parametrize(
    "text", ["no markers", f"{BLOCK_START} only start", f"{BLOCK_END} only end"]
)
def test_replace_block_requires_markers(text: str):
    with pytest.raises(ValueError):
        replace_block(text, "x")
