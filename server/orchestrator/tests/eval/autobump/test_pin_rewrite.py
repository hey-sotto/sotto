# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pin rewriting replaces the pin at manifest sites only, all or nothing (#53)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump import pinsites
from orchestrator.eval.autobump.pinsites import (
    BLOCK_END,
    BLOCK_START,
    COMPARISON_PATH,
    GUIDE_PATH,
    PinSiteError,
    load_manifest,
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
    (tree / "decoy.txt").write_text(f"not listed {OLD}\n", encoding="utf-8")
    changed = rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert sorted(changed) == ["a/one.py", "b/two.md"]
    assert (tree / "a/one.py").read_text() == f'PIN = "{NEW}"\n'
    assert (tree / "b/two.md").read_text() == f"pin {NEW} and again {NEW}\n"
    assert (tree / "decoy.txt").read_text() == f"not listed {OLD}\n"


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
    assert rewrite_pin(tree, OLD, NEW, MANIFEST) == []
    assert _snapshot(tree) == after


def test_mixed_tree_raises_and_leaves_tree_untouched(tree: Path) -> None:
    (tree / "a/one.py").write_text(f'PIN = "{NEW}"\n', encoding="utf-8")
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="mixed"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert _snapshot(tree) == before


def test_crlf_and_missing_trailing_newline_survive(tree: Path) -> None:
    (tree / "a/one.py").write_bytes(f"x\r\nPIN {OLD}\r\ny\rz".encode())
    (tree / "b/two.md").write_bytes(f"{OLD} {OLD}".encode())
    rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert (tree / "a/one.py").read_bytes() == f"x\r\nPIN {NEW}\r\ny\rz".encode()
    assert (tree / "b/two.md").read_bytes() == f"{NEW} {NEW}".encode()


@pytest.mark.parametrize("key", ["../outside.txt", "/etc/hosts", "a/../../outside.txt"])
def test_manifest_key_outside_root_is_refused(tree: Path, key: str) -> None:
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="outside"):
        rewrite_pin(tree, OLD, NEW, {**MANIFEST, key: 1})
    assert _snapshot(tree) == before


def test_staging_failure_leaves_tree_untouched_and_no_temp_files(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pinsites.tempfile.mkstemp
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> tuple[int, str]:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(pinsites.tempfile, "mkstemp", flaky)
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="disk full"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert _snapshot(tree) == before
    assert list(tree.rglob(".pin-*")) == []


def test_new_pin_containing_old_is_not_fooled(tree: Path) -> None:
    old, new = "9.1.2", "9.1.21"
    (tree / "a/one.py").write_text(f"{old}\n", encoding="utf-8")
    (tree / "b/two.md").write_text(f"{old} {old}\n", encoding="utf-8")
    assert sorted(rewrite_pin(tree, old, new, MANIFEST)) == ["a/one.py", "b/two.md"]
    assert (tree / "b/two.md").read_text() == f"{new} {new}\n"
    assert rewrite_pin(tree, old, new, MANIFEST) == []
    assert (tree / "b/two.md").read_text() == f"{new} {new}\n"


def test_old_pin_containing_new_is_not_fooled(tree: Path) -> None:
    old, new = "9.1.21", "9.1.2"
    (tree / "a/one.py").write_text(f"{old}\n", encoding="utf-8")
    (tree / "b/two.md").write_text(f"{old} {old}\n", encoding="utf-8")
    rewrite_pin(tree, old, new, MANIFEST)
    assert (tree / "a/one.py").read_text() == f"{new}\n"
    assert rewrite_pin(tree, old, new, MANIFEST) == []


def test_same_pin_is_a_noop(tree: Path) -> None:
    before = _snapshot(tree)
    assert rewrite_pin(tree, OLD, OLD, MANIFEST) == []
    assert _snapshot(tree) == before


def _comparison(pin: str) -> dict[str, Any]:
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


def test_refresh_without_markers_raises_and_leaves_guide(tree: Path) -> None:
    guide = tree / GUIDE_PATH
    guide.parent.mkdir(parents=True)
    comp = tree / COMPARISON_PATH
    comp.parent.mkdir(parents=True)
    guide.write_bytes(b"no markers\r\n")
    comp.write_text(json.dumps(_comparison(NEW)), encoding="utf-8")
    with pytest.raises(ValueError, match="marker"):
        refresh_published_state(tree)
    assert guide.read_bytes() == b"no markers\r\n"


def test_refresh_without_comparison_raises(tree: Path) -> None:
    guide = tree / GUIDE_PATH
    guide.parent.mkdir(parents=True)
    guide.write_text(f"{BLOCK_START}\n{BLOCK_END}\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        refresh_published_state(tree)


def test_non_utf8_manifest_file_is_rewritten_as_bytes(tree: Path) -> None:
    (tree / "a/one.py").write_bytes(b"\xff\xfe" + OLD.encode() + b"\x80")
    rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert (tree / "a/one.py").read_bytes() == b"\xff\xfe" + NEW.encode() + b"\x80"


def test_replace_failure_removes_remaining_temp_files(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pinsites.os.replace
    calls = {"n": 0}

    def flaky(src: Any, dst: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("replace failed")
        real(src, dst)

    monkeypatch.setattr(pinsites.os, "replace", flaky)
    with pytest.raises(OSError, match="replace failed"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert list(tree.rglob(".pin-*")) == []


def test_two_keys_for_one_file_through_a_symlink_are_refused(tree: Path) -> None:
    (tree / "link.py").symlink_to(tree / "a/one.py")
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="same file"):
        rewrite_pin(tree, OLD, NEW, {**MANIFEST, "link.py": 1})
    assert _snapshot(tree) == before


def test_symlink_escaping_root_is_refused(
    tree: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "x.txt"
    outside.write_text(f"{OLD}\n", encoding="utf-8")
    (tree / "esc.txt").symlink_to(outside)
    with pytest.raises(PinSiteError, match="outside"):
        rewrite_pin(tree, OLD, NEW, {"esc.txt": 1})
    assert outside.read_text() == f"{OLD}\n"


@pytest.mark.parametrize("count", [0, -1])
def test_non_positive_expected_count_is_refused(tree: Path, count: int) -> None:
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="at least 1"):
        rewrite_pin(tree, OLD, NEW, {**MANIFEST, "a/one.py": count})
    assert _snapshot(tree) == before


def test_load_manifest_refuses_non_positive_count(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"x.md": 0}), encoding="utf-8")
    with pytest.raises(PinSiteError, match="at least 1"):
        load_manifest(path)


def test_fdopen_failure_closes_fd_and_removes_temp(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pinsites.tempfile.mkstemp
    fds: list[int] = []

    def record(*args: Any, **kwargs: Any) -> tuple[int, str]:
        fd, name = real(*args, **kwargs)
        fds.append(fd)
        return fd, name

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("fdopen failed")

    monkeypatch.setattr(pinsites.tempfile, "mkstemp", record)
    monkeypatch.setattr(pinsites.os, "fdopen", boom)
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="fdopen failed"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert _snapshot(tree) == before
    assert list(tree.rglob(".pin-*")) == []
    for fd in fds:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_write_failure_surfaces_as_pin_site_error(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("copymode failed")

    monkeypatch.setattr(pinsites.shutil, "copymode", boom)
    before = _snapshot(tree)
    with pytest.raises(PinSiteError, match="copymode failed"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
    assert _snapshot(tree) == before
    assert list(tree.rglob(".pin-*")) == []


def test_read_oserror_becomes_pin_site_error(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.read_bytes

    def flaky(self: Path) -> bytes:
        if self.name == "two.md":
            raise PermissionError("denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", flaky)
    with pytest.raises(PinSiteError, match=r"b/two\.md.*denied"):
        rewrite_pin(tree, OLD, NEW, MANIFEST)
