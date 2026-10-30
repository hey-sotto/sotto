# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the persisted active-model preference (issue #226).

The active model must survive an orchestrator restart, so it is mirrored to a
small JSON file. These assert the round-trip, the restart semantics, the clear,
and the graceful degradation of a missing or malformed file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.model_prefs import ModelPrefs, resolve_selected_model


def test_absent_file_reads_as_no_active(tmp_path: Path) -> None:
    """A never-written prefs file means no active model, not an error."""
    prefs = ModelPrefs(tmp_path / "prefs.json")
    assert prefs.get_active() is None


def test_set_active_persists_across_reload(tmp_path: Path) -> None:
    """A set active model survives a fresh ModelPrefs (a simulated restart)."""
    path = tmp_path / "prefs.json"
    ModelPrefs(path).set_active("gemma4:31b")
    assert ModelPrefs(path).get_active() == "gemma4:31b"


def test_set_active_none_clears_the_pin(tmp_path: Path) -> None:
    """Clearing the active model persists as no active on reload."""
    path = tmp_path / "prefs.json"
    prefs = ModelPrefs(path)
    prefs.set_active("gemma4:31b")
    prefs.set_active(None)
    assert prefs.get_active() is None
    assert ModelPrefs(path).get_active() is None


def test_set_active_creates_parent_directory(tmp_path: Path) -> None:
    """The prefs file is written even when its parent dir does not exist yet."""
    path = tmp_path / "nested" / "dir" / "prefs.json"
    ModelPrefs(path).set_active("gemma4:26b")
    assert path.exists()
    assert ModelPrefs(path).get_active() == "gemma4:26b"


def test_a_failed_write_keeps_the_previous_pick(tmp_path: Path) -> None:
    """A pick that cannot be saved is not served from the cache either."""
    path = tmp_path / "prefs.json"
    prefs = ModelPrefs(path)
    prefs.set_active("gemma4:26b")
    # A directory where the temp file goes makes the write fail.
    (tmp_path / "prefs.json.tmp").mkdir()
    with pytest.raises(OSError):
        prefs.set_active("gemma4:31b")
    assert prefs.get_active() == "gemma4:26b"
    assert ModelPrefs(path).get_active() == "gemma4:26b"


def test_malformed_file_degrades_to_no_active(tmp_path: Path) -> None:
    """An unparseable prefs file degrades to no active model rather than raising."""
    path = tmp_path / "prefs.json"
    path.write_text("{not json", encoding="utf-8")
    assert ModelPrefs(path).get_active() is None


def test_empty_string_active_reads_as_none(tmp_path: Path) -> None:
    """A persisted empty string is normalized to no active model."""
    path = tmp_path / "prefs.json"
    path.write_text('{"active": ""}', encoding="utf-8")
    assert ModelPrefs(path).get_active() is None


@pytest.mark.parametrize(
    ("persisted", "configured", "expected"),
    [
        ("gemma4:31b-mlx", "gemma4:e4b", "gemma4:31b-mlx"),
        (None, "gemma4:e4b", "gemma4:e4b"),
        (None, None, "rec:tag"),
        ("", "", "rec:tag"),
    ],
)
def test_resolve_selected_model_order(
    persisted: str | None, configured: str | None, expected: str
) -> None:
    """The in-app pick wins, then SOTTO_MODEL, then the packaged recommendation."""
    assert (
        resolve_selected_model(persisted=persisted, configured=configured, recommended="rec:tag")
        == expected
    )


@pytest.mark.parametrize(
    ("persisted", "configured", "expected"),
    [
        ("foo", None, "foo:latest"),
        (None, "foo", "foo:latest"),
        (None, "localhost:5000/org/model", "localhost:5000/org/model:latest"),
        (None, "foo:latest", "foo:latest"),
    ],
)
def test_resolve_selected_model_spells_a_bare_name_as_latest(
    persisted: str | None, configured: str | None, expected: str
) -> None:
    """A tagless name resolves to `name:latest`, the spelling Ollama lists."""
    assert (
        resolve_selected_model(persisted=persisted, configured=configured, recommended="rec:tag")
        == expected
    )
