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
    assert "`m:b`" not in body
    assert "3 stay as historical measurements on 0.5.0 and 1.0.0," in body
    assert body.count("1.0.0") == 1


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


def _rows(*engines: str | None) -> list[dict]:
    return [{"model_tag": f"m:{i}", "engine_version": e} for i, e in enumerate(engines)]


def test_engines_sort_numerically():
    comparison = {
        "pinned_engine": "9.9.9",
        "recommended": "m:0",
        "rows": _rows("9.9.9", "0.32.14", "0.32.5", "0.40.19", "0.40.13"),
    }
    assert "on 0.32.5, 0.32.14, 0.40.13 and 0.40.19," in render_published_state(comparison)


def test_single_model_is_singular():
    comparison = {"pinned_engine": "9.9.9", "recommended": "m:0", "rows": _rows("9.9.9")}
    body = render_published_state(comparison)
    assert "1 model." in body
    assert "1 models" not in body


def test_all_rows_on_the_pin():
    comparison = {
        "pinned_engine": "9.9.9",
        "recommended": "m:0",
        "rows": _rows("9.9.9", "9.9.9"),
    }
    body = render_published_state(comparison)
    assert "2 models" in body
    assert "historical" not in body
    assert "`m:0` and `m:1`" in body
    assert "The recommended model is `m:0`." in body


def test_no_rows_on_the_pin():
    comparison = {"pinned_engine": "9.9.9", "recommended": "m:0", "rows": _rows("1.0.0")}
    body = render_published_state(comparison)
    assert "None are measured on the pinned Ollama 9.9.9." in body


def test_null_engine_version_counts_as_off_pin():
    comparison = {
        "pinned_engine": "9.9.9",
        "recommended": "m:0",
        "rows": _rows("9.9.9", None, "1.0.0"),
    }
    body = render_published_state(comparison)
    assert "The other 2 stay as historical measurements on 1.0.0 and unknown engines," in body


def test_replace_block_ignores_an_earlier_end_marker():
    text = f"{BLOCK_END}\n{BLOCK_START}\nold\n{BLOCK_END}\n"
    assert replace_block(text, "\nnew\n") == f"{BLOCK_END}\n{BLOCK_START}\nnew\n{BLOCK_END}\n"


def test_replace_block_misordered_markers_message():
    with pytest.raises(ValueError, match="end marker"):
        replace_block(f"{BLOCK_END}\n{BLOCK_START}\n", "x")


def test_replace_block_names_the_missing_marker():
    with pytest.raises(ValueError, match="start marker"):
        replace_block("nothing", "x")
