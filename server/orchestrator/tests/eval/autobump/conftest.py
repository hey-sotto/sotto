# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Shared fakes for the autobump tests (#53).

Nothing here reads or writes the real HOME, launchd, the network, Ollama or GitHub.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest


class FakeClock:
    """A settable clock. Later tasks extend it with sleep and deadline helpers.

    Arguments:
        now: The starting instant. Defaults to a fixed Monday 00:30 UTC.
    """

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2026, 12, 7, 0, 30, tzinfo=UTC)

    def now(self) -> datetime:
        """Return the current fake instant."""
        return self._now

    def advance(self, **kwargs: float) -> datetime:
        """Move the clock forward and return the new instant.

        Arguments:
            **kwargs: `timedelta` fields (`seconds`, `minutes`, `hours`, `days`).

        Returns:
            The instant after advancing.
        """
        self._now += timedelta(**kwargs)
        return self._now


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
