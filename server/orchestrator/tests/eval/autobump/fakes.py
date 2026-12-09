# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Plain fakes for the autobump tests (#53). Fixtures that wrap them live in `conftest.py`."""

from __future__ import annotations

from collections.abc import Callable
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

    def sleep(self, seconds: float) -> None:
        """Advance the clock instead of waiting."""
        self._now += timedelta(seconds=seconds)


class FakeProc:
    """A fake process table (pid to start time) for the `ProcInfo` protocol."""

    def __init__(self, own: int = 100, table: dict[int, str] | None = None) -> None:
        self.own = own
        self.table = {own: "t100"} if table is None else table

    def pid_alive(self, pid: int) -> bool:
        return pid in self.table

    def start_time(self, pid: int) -> str | None:
        return self.table.get(pid)

    def own_pid(self) -> int:
        return self.own


class FakeLaunchctl:
    """A fake `Launchctl` that tracks loaded labels and records every call.

    Arguments:
        loaded: Labels loaded at the start.
        fail: Operation names (`stop`, `start`, `kickstart`, `remove`) that raise `RuntimeError`.
        on_call: Optional hook run with (operation, label) before each operation takes effect.
    """

    def __init__(
        self,
        loaded: set[str] | None = None,
        fail: set[str] | None = None,
        on_call: Callable[[str, str], None] | None = None,
    ) -> None:
        self.loaded = set(loaded or ())
        self.fail = set(fail or ())
        self.on_call = on_call
        self.calls: list[tuple[str, str]] = []

    def _do(self, op: str, label: str) -> None:
        self.calls.append((op, label))
        if self.on_call is not None:
            self.on_call(op, label)
        if op in self.fail:
            raise RuntimeError(f"launchctl {op} failed (1)")

    def stop(self, label: str) -> None:
        self._do("stop", label)
        self.loaded.discard(label)

    def start(self, label: str) -> None:
        self._do("start", label)
        self.loaded.add(label)

    def kickstart(self, label: str) -> None:
        self._do("kickstart", label)

    def remove(self, label: str) -> None:
        self._do("remove", label)
        self.loaded.discard(label)

    def is_loaded(self, label: str) -> bool:
        return label in self.loaded


class FakeOllama:
    """A fake `OllamaClient` with a settable version and resident list."""

    def __init__(self, version: str = "0.0.0", resident: list[str] | None = None) -> None:
        self._version = version
        self.resident = list(resident or ())

    def version(self) -> str:
        return self._version

    def resident_models(self) -> list[str]:
        return list(self.resident)

    def ready(self, model: str) -> bool:
        return model in self.resident
