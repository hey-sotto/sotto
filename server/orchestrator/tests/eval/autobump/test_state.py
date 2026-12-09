# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump state file (#53)."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest

from orchestrator.eval.autobump import state as state_mod
from orchestrator.eval.autobump.state import (
    InstalledInfo,
    PendingMerge,
    State,
    StateCorruptError,
    StateStore,
    clear_paused,
    paused,
    set_paused,
)


def _full_state() -> State:
    return State(
        attempted={"0.39.5": "merged", "0.41.0": "tripped"},
        installed={"0.41.0": InstalledInfo(checksum_ok=True, evaluated=True, pr=70)},
        pending_merge={70: PendingMerge(guards_json='{"ok": true}', content_hash="abc123")},
        agents_stopped=True,
        shadow_completed=2,
        token_expiry=date(2027, 3, 1),
        unpushed_result={"version": "0.41.0", "n": 3},
    )


def test_roundtrip(tmp_state_dir: Path) -> None:
    store = StateStore(tmp_state_dir)
    store.save(_full_state())
    assert store.load() == _full_state()
    raw = json.loads((tmp_state_dir / "state.json").read_text())
    assert raw["token_expiry"] == "2027-03-01"


def test_missing_file_loads_defaults(tmp_state_dir: Path) -> None:
    state = StateStore(tmp_state_dir).load()
    assert state == State()
    assert state.token_expiry is None
    assert state.unpushed_result is None


def test_unknown_keys_survive_roundtrip(tmp_state_dir: Path) -> None:
    path = tmp_state_dir / "state.json"
    path.write_text(json.dumps({"shadow_completed": 1, "future_field": {"a": 1}}))
    store = StateStore(tmp_state_dir)
    state = store.load()
    assert state.shadow_completed == 1
    state.shadow_completed = 2
    store.save(state)
    raw = json.loads(path.read_text())
    assert raw["future_field"] == {"a": 1}
    assert raw["shadow_completed"] == 2


def test_atomic_save_survives_interrupted_write(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = StateStore(tmp_state_dir)
    store.save(State(shadow_completed=1))
    before = (tmp_state_dir / "state.json").read_text()

    def boom(src: object, dst: object) -> None:
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.save(State(shadow_completed=5))
    monkeypatch.undo()

    assert (tmp_state_dir / "state.json").read_text() == before
    assert store.load().shadow_completed == 1
    assert [p.name for p in tmp_state_dir.iterdir()] == ["state.json"]


def test_corrupt_file_raises_clear_error(tmp_state_dir: Path) -> None:
    path = tmp_state_dir / "state.json"
    path.write_text("{not json")
    with pytest.raises(StateCorruptError) as info:
        StateStore(tmp_state_dir).load()
    assert str(path) in str(info.value)
    path.write_text("[1, 2]")
    with pytest.raises(StateCorruptError):
        StateStore(tmp_state_dir).load()
    path.write_text(json.dumps({"token_expiry": "not-a-date"}))
    with pytest.raises(StateCorruptError):
        StateStore(tmp_state_dir).load()


def test_paused_file_semantics(tmp_state_dir: Path) -> None:
    assert paused(tmp_state_dir) is False
    set_paused(tmp_state_dir, "engine switch failed")
    assert paused(tmp_state_dir) is True
    assert "engine switch failed" in (tmp_state_dir / "paused").read_text()
    clear_paused(tmp_state_dir)
    assert paused(tmp_state_dir) is False
    clear_paused(tmp_state_dir)  # idempotent


def test_state_dir_is_created_under_given_home_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    target = tmp_path / "elsewhere" / "nested" / "state"
    store = StateStore(target)
    assert not target.exists()  # constructing writes nothing
    store.save(State())
    assert (target / "state.json").is_file()
    set_paused(tmp_path / "other", "why")
    assert list(fake_home.iterdir()) == []
    assert callable(state_mod.default_state_dir)  # documented default, never called here
