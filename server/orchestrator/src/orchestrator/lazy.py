# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A holder that builds a durable object on first use instead of at import.

Importing :mod:`orchestrator.main` must open no database file and run no migration,
because a script run from a development checkout would otherwise migrate the live
store at the default data directory. The process-wide stores are therefore held by
:class:`Lazy`, which builds the real object the first time anything touches it. The
lifespan calls :meth:`Lazy.resolve` at startup so a bad store configuration still fails
the service before it serves a request.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, cast


class Lazy[T]:
    """Forward attribute access to an object built once, on first use.

    The module-level names that hold it (``store``, ``memory_store``, ...) can be
    read, called through, and replaced (a test assigns its own object over the name)
    exactly like the object itself.
    """

    def __init__(self, factory: Callable[[], T]) -> None:
        """Hold ``factory`` without calling it.

        Arguments:
            factory: Builds the real object. It runs at most once, under a lock.
        """
        self._factory = factory
        self._lock = threading.Lock()
        self._value: T | None = None
        self._built = False

    def resolve(self) -> T:
        """Return the real object, building it on the first call.

        Returns:
            The built object.
        """
        if not self._built:
            with self._lock:
                if not self._built:
                    self._value = self._factory()
                    self._built = True
        return cast("T", self._value)

    @property
    def built(self) -> bool:
        """Whether the real object has been built yet."""
        return self._built

    def close(self) -> None:
        """Close the real object if it was built; do nothing (and open nothing) if not."""
        if self._built:
            cast("Any", self._value).close()

    def __getattr__(self, name: str) -> Any:
        """Build the real object and return its attribute ``name``."""
        if name.startswith("__") or name in {"_factory", "_lock", "_value", "_built"}:
            raise AttributeError(name)
        return getattr(self.resolve(), name)
