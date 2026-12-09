# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pin rewriting replaces the pin at manifest sites only, all or nothing (#53)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.eval.autobump.pinsites import (
    BLOCK_END,
    BLOCK_START,
    COMPARISON_PATH,
    GUIDE_PATH,
    PinSiteError,
    refresh_published_state,
    render_published_state,
    rewrite_pin,
)

OLD = "9.1.1"
NEW = "9.1.2"
MANIFEST = {"a/one.py": 1, "b/two.md": 2}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a/one.py").write_text(f'PIN = "{OLD}"\n', encoding="utf-8")
    (tmp_path / "b/two.md").write_text(f"pin {OLD} and again {OLD}\n", encoding="utf-8")
    return tmp_path


def _snapshot(root: Path) -> dict[str, bytes]:
    return {f: (root / f).read_bytes() for f in MANIFEST}


def test_rewrite_changes_exactly_manifest_files(tree: Path) -> None:
    changed = rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert sorted(changed) == ["a/one.py", "b/two.md"]
    assert (tree / "a/one.py").read_text() == f'PIN = "{NEW}"\n'
    assert (tree / "b/two.md").read_text() == f"pin {NEW} and again {NEW}\n"


def test_count_mismatch_raises_and_leaves_tree_untouched(tree: Path) -> None:
    (tree / "b/two.md").write_text(f"only once {OLD}\n", encoding="utf-8")
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match=r"b/two\.md"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert _snapshot(tree) == before


def test_missing_file_raises_and_leaves_tree_untouched(tree: Path) -> None:
    (tree / "b/two.md").unlink()
    before = (tree / "a/one.py").read_bytes()
    with pytest.raises(PinSiteError):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert (tree / "a/one.py").read_bytes() == before


def test_idempotent_on_new_pin(tree: Path) -> None:
    rewrite_pin(tree, OLD, NEW, MANIFEST)
    after = _snapshot(tree)
    # A second run finds no old pin where the manifest expects it, so it must refuse
    # rather than silently pass; the tree stays as the first run left it.
    with pytest.raises(PinSiteError):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert _snapshot(tree) == after


def test_same_pin_is_a_noop(tree: Path) -> None:
    before = _snapshot(tree)
    assert rewrite_pin(tree, OLD, OLD, MANIFEST) == []
    assert _snapshot(tree) == before


def _comparison(pin: str) -> dict:
    return {
        "pinned_engine": pin,
        "recommended": "m:a",
        "rows": [
            {"model_tag": "m:a", "engine_version": pin},
            {"model_tag": "m:b", "engine_version": "9.0.0"},
        ],
    }


def test_refresh_agrees_with_rewrite(tree: Path) -> None:
    guide = tree / GUIDE_PATH
    guide.parent.mkdir(parents=True)
    comp = tree / COMPARISON_PATH
    comp.parent.mkdir(parents=True)
    guide.write_text(
        f"intro\n{BLOCK_START}\n- Published state: pin {OLD}.\n{BLOCK_END}\noutro\n",
        encoding="utf-8",
    )
    manifest = {**MANIFEST, GUIDE_PATH: 1}
    rewrite_pin(tree, OLD, NEW, manifest)
    comp.write_text(json.dumps(_comparison(NEW)), encoding="utf-8")
    refresh_published_state(tree)
    text = guide.read_text(encoding="utf-8")
    assert (
        text
        == f"intro\n{BLOCK_START}{render_published_state(_comparison(NEW))}{BLOCK_END}\noutro\n"
    )
