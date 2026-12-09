# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Plain fakes for the autobump tests (#53). Fixtures that wrap them live in `conftest.py`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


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
