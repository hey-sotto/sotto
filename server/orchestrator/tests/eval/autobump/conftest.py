# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Shared fakes for the autobump tests (#53).

Nothing here reads or writes the real HOME, launchd, the network, Ollama or GitHub.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .fakes import FakeClock


@pytest.fixture
def fake_clock() -> FakeClock:
    """A fresh `FakeClock`."""
    return FakeClock()


@pytest.fixture
def tmp_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty state directory under tmp_path, with HOME pointed at tmp_path too.

    Code that resolves `~` lands in the scratch tree, never the real home.

    Arguments:
        tmp_path: The pytest scratch directory.
        monkeypatch: Used to point HOME and XDG_STATE_HOME at the scratch tree.

    Returns:
        The empty state directory.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "home" / ".local" / "state"))
    state = tmp_path / "state"
    state.mkdir()
    return state
