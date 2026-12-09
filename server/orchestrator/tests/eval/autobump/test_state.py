# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump state file (#53)."""

from __future__ import annotations

import contextlib
import json
import os
import stat
from datetime import date
from pathlib import Path

import pytest

from orchestrator.eval.autobump.state import (
    PAUSE_REASON_CODES,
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
        pending_merge={
            70: PendingMerge(guards_json='{"ok": true}', content_hash="abc123", base_sha="f" * 40)
        },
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


@pytest.mark.parametrize("step", ["fdopen", "fsync", "replace"])
def test_atomic_save_survives_interrupted_write(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    store = StateStore(tmp_state_dir)
    store.save(State(shadow_completed=1))
    before = (tmp_state_dir / "state.json").read_bytes()

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("interrupted")

    monkeypatch.setattr(os, step, boom)
    with pytest.raises(OSError):
        store.save(State(shadow_completed=5))
    monkeypatch.undo()

    assert (tmp_state_dir / "state.json").read_bytes() == before
    assert [p.name for p in tmp_state_dir.iterdir()] == ["state.json"]


@pytest.mark.parametrize("step", ["fdopen", "fsync", "replace"])
def test_interrupted_set_paused_leaves_no_partial_file(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("interrupted")

    monkeypatch.setattr(os, step, boom)
    with pytest.raises(OSError):
        set_paused(tmp_state_dir, "manual")
    monkeypatch.undo()
    assert list(tmp_state_dir.iterdir()) == []
    assert paused(tmp_state_dir) is False


def test_corrupt_file_raises_clear_error(tmp_state_dir: Path) -> None:
    path = tmp_state_dir / "state.json"
    path.write_text("{not json")
    with pytest.raises(StateCorruptError) as info:
        StateStore(tmp_state_dir).load()
    assert str(path) in str(info.value)
    path.write_text("[1, 2]")
    with pytest.raises(StateCorruptError):
        StateStore(tmp_state_dir).load()


def test_non_utf8_file_raises_corrupt_error(tmp_state_dir: Path) -> None:
    path = tmp_state_dir / "state.json"
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(StateCorruptError) as info:
        StateStore(tmp_state_dir).load()
    assert str(path) in str(info.value)


_ENTRY_OK = {"checksum_ok": True, "evaluated": True, "pr": 1}


@pytest.mark.parametrize(
    ("raw", "field"),
    [
        ({"token_expiry": "not-a-date"}, "token_expiry"),
        ({"token_expiry": ""}, "token_expiry"),
        ({"token_expiry": 20270301}, "token_expiry"),
        ({"agents_stopped": "false"}, "agents_stopped"),
        ({"agents_stopped": 0}, "agents_stopped"),
        ({"shadow_completed": True}, "shadow_completed"),
        ({"shadow_completed": "3"}, "shadow_completed"),
        ({"shadow_completed": 3.9}, "shadow_completed"),
        ({"attempted": []}, "attempted"),
        ({"attempted": {"0.1.0": {"a": 1}}}, "attempted"),
        ({"attempted": {"0.1.0": 5}}, "attempted"),
        ({"installed": []}, "installed"),
        ({"installed": {"0.1.0": "x"}}, "installed"),
        ({"installed": {"0.1.0": {**_ENTRY_OK, "checksum_ok": "no"}}}, "checksum_ok"),
        ({"installed": {"0.1.0": {**_ENTRY_OK, "evaluated": 1}}}, "evaluated"),
        ({"installed": {"0.1.0": {**_ENTRY_OK, "pr": "7"}}}, "pr"),
        ({"installed": {"0.1.0": {**_ENTRY_OK, "pr": True}}}, "pr"),
        ({"pending_merge": []}, "pending_merge"),
        ({"pending_merge": {"7": "x"}}, "pending_merge"),
        ({"pending_merge": {"7": {"guards_json": 5, "content_hash": "a"}}}, "guards_json"),
        ({"pending_merge": {"7": {"guards_json": "{}", "content_hash": None}}}, "content_hash"),
        (
            {"pending_merge": {"7": {"guards_json": "{}", "content_hash": "a", "base_sha": 5}}},
            "base_sha",
        ),
        ({"unpushed_result": [1]}, "unpushed_result"),
        ({"unpushed_result": "x"}, "unpushed_result"),
    ],
)
def test_wrong_types_raise_naming_the_field(
    tmp_state_dir: Path, raw: dict[str, object], field: str
) -> None:
    (tmp_state_dir / "state.json").write_text(json.dumps(raw))
    with pytest.raises(StateCorruptError) as info:
        StateStore(tmp_state_dir).load()
    assert f"'{field}'" in str(info.value)
    assert str(tmp_state_dir / "state.json") in str(info.value)


@pytest.mark.parametrize("key", ["07", " 7", "-1", "+7", "0", "7.0", "", "x", "\u0667"])
def test_bad_pending_merge_keys_raise(tmp_state_dir: Path, key: str) -> None:
    entry = {"guards_json": "{}", "content_hash": "h"}
    (tmp_state_dir / "state.json").write_text(json.dumps({"pending_merge": {key: entry}}))
    with pytest.raises(StateCorruptError):
        StateStore(tmp_state_dir).load()


def test_paused_file_semantics(tmp_state_dir: Path) -> None:
    assert paused(tmp_state_dir) is False
    set_paused(tmp_state_dir, "switch_failed")
    assert paused(tmp_state_dir) is True
    assert (tmp_state_dir / "paused").read_text() == "switch_failed\n"
    clear_paused(tmp_state_dir)
    assert paused(tmp_state_dir) is False
    clear_paused(tmp_state_dir)  # idempotent


def test_set_paused_rejects_unknown_reason(tmp_state_dir: Path) -> None:
    for bad in ["because", "manual\nextra", "", "token=abc"]:
        with pytest.raises(ValueError):
            set_paused(tmp_state_dir, bad)  # type: ignore[arg-type]
    assert paused(tmp_state_dir) is False


def test_secret_like_extra_keys_are_dropped_on_load(tmp_state_dir: Path) -> None:
    path = tmp_state_dir / "state.json"
    path.write_text(
        json.dumps(
            {
                "api_Token": "x",
                "client_SECRET": "x",
                "ssh_key": "x",
                "Password": "x",
                "credentials": "x",
                "harmless": 1,
                "installed": {"0.1.0": {**_ENTRY_OK, "auth_token": "x", "note": "n"}},
                "pending_merge": {"7": {"guards_json": "{}", "content_hash": "h", "secret": "x"}},
            }
        )
    )
    store = StateStore(tmp_state_dir)
    store.save(store.load())
    text = path.read_text()
    for needle in [
        "api_Token",
        "client_SECRET",
        "ssh_key",
        "Password",
        "credentials",
        "auth_token",
    ]:
        assert needle not in text
    raw = json.loads(text)
    assert raw["harmless"] == 1
    assert raw["installed"]["0.1.0"]["note"] == "n"
    assert "secret" not in raw["pending_merge"]["7"]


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
    set_paused(tmp_path / "other", "manual")
    assert (tmp_path / "other" / "paused").is_file()
    assert list(fake_home.iterdir()) == []  # nothing leaked into HOME


def test_created_dir_and_files_are_private(tmp_path: Path) -> None:
    target = tmp_path / "fresh" / "state"
    StateStore(target).save(State())
    set_paused(target, "manual")
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert stat.S_IMODE((target / "state.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((target / "paused").stat().st_mode) == 0o600


def test_existing_dir_mode_is_left_alone(tmp_path: Path) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    target.chmod(0o755)
    StateStore(target).save(State())
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


def test_state_path_that_is_a_directory_raises_corrupt_error(tmp_state_dir: Path) -> None:
    (tmp_state_dir / "state.json").mkdir()
    with pytest.raises(StateCorruptError) as info:
        StateStore(tmp_state_dir).load()
    assert str(tmp_state_dir / "state.json") in str(info.value)


@pytest.mark.parametrize("step", [None, "fsync", "replace"])
def test_atomic_write_never_closes_a_descriptor_fdopen_already_closed(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch, step: str | None
) -> None:
    closed: list[int] = []
    real_close = os.close

    def record(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("interrupted")

    monkeypatch.setattr(os, "close", record)
    if step:
        monkeypatch.setattr(os, step, boom)
    with contextlib.suppress(OSError):
        StateStore(tmp_state_dir).save(State())
    assert closed == []


def test_fdopen_failure_closes_the_descriptor_once(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[int] = []
    real_close = os.close

    def record(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("interrupted")

    monkeypatch.setattr(os, "close", record)
    monkeypatch.setattr(os, "fdopen", boom)
    with pytest.raises(OSError):
        StateStore(tmp_state_dir).save(State())
    assert len(closed) == 1


def test_pause_reason_codes_are_exported() -> None:
    assert "token_failure" in PAUSE_REASON_CODES
    assert isinstance(PAUSE_REASON_CODES, tuple)


def test_secret_filter_matches_whole_words_only(tmp_state_dir: Path) -> None:
    path = tmp_state_dir / "state.json"
    names = ["key_version", "monkey", "api_key", "apikey", "private-key", "auth_token"]
    path.write_text(json.dumps(dict.fromkeys(names, 1)))
    store = StateStore(tmp_state_dir)
    store.save(store.load())
    raw = json.loads(path.read_text())
    assert {"key_version", "monkey"} <= raw.keys()
    assert not {"api_key", "apikey", "private-key", "auth_token"} & raw.keys()


def test_pending_base_sha_defaults_to_none(tmp_state_dir: Path) -> None:
    (tmp_state_dir / "state.json").write_text(
        json.dumps({"pending_merge": {"7": {"guards_json": "{}", "content_hash": "h"}}})
    )
    assert StateStore(tmp_state_dir).load().pending_merge[7].base_sha is None


def test_autobump_extra_keys_survive_save_and_load(tmp_state_dir: Path) -> None:
    store = StateStore(tmp_state_dir)
    state = State()
    state.extra["created_prs"] = {"0.41.7": 101}
    state.installed["0.41.7"] = InstalledInfo(
        extra={"signature_state": "valid", "team_id": "ABCDE12345"}
    )
    store.save(state)
    loaded = store.load()
    assert loaded.extra["created_prs"] == {"0.41.7": 101}
    assert loaded.installed["0.41.7"].extra == {
        "signature_state": "valid",
        "team_id": "ABCDE12345",
    }
