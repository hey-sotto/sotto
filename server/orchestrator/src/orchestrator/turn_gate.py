# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Serialize turns that share a client turn id (idempotent retry, issue #445).

A retried turn can reach the Mac while the first attempt is still running (the link
dropped, the Mac kept generating). Both carry the same ``(chat, turn id)``. Letting
them run side by side would store the reply twice and could dispatch a tool twice,
so the second waits for the first to finish and then finds its stored reply.

The gate is in-process state, which is enough: a restart ends every running turn,
and what a finished turn leaves behind (the keyed message, the reply, the recorded
tool calls) lives in the store.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

type TurnKey = tuple[str, str]
"""A chat id and the client's turn id."""


@dataclass(slots=True)
class _Slot:
    """One key's lock and the number of requests holding or waiting on it."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class TurnGate:
    """Hands out one turn at a time per ``(chat, turn id)`` key."""

    def __init__(self) -> None:
        self._slots: dict[TurnKey, _Slot] = {}

    async def acquire(self, key: TurnKey, *, timeout: float) -> Callable[[], None]:
        """Wait for the key to be free and take it.

        Arguments:
            key: The chat id and turn id.
            timeout: Seconds to wait for a running turn with the same key.

        Returns:
            A release function. Calling it more than once is harmless.

        Raises:
            TimeoutError: If the running turn did not finish within ``timeout``.
        """
        slot = self._slots.get(key)
        if slot is None:
            slot = self._slots[key] = _Slot()
        slot.users += 1
        try:
            await asyncio.wait_for(slot.lock.acquire(), timeout)
        except BaseException:
            self._leave(key, slot)
            raise
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            slot.lock.release()
            self._leave(key, slot)

        return release

    def _leave(self, key: TurnKey, slot: _Slot) -> None:
        """Drop one user of a slot and forget the slot when none are left."""
        slot.users -= 1
        if slot.users == 0 and self._slots.get(key) is slot:
            del self._slots[key]
