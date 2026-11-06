# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Track which models the turns in flight are using (#418).

A turn reads the selected model once and sends every request of that turn to it:
each tool-loop step, the voice reply, and the memory capture after the reply. A
switch that unloaded the previous model while such a turn was still running would
make the turn's next request load it again, and with ``OLLAMA_KEEP_ALIVE=-1`` it
would then stay resident next to the new model. So a turn holds the tag it read for
as long as it runs, and the switch waits for the previous tag to go idle before it
unloads it (see :mod:`orchestrator.models_rest`).

The registry is plain counting on the event loop. A turn must take its hold in the
same synchronous step as reading the selected model (no ``await`` between the two),
so a switch can never land between the read and the hold.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable

from orchestrator.model.tags import canonical_tag

logger = logging.getLogger(__name__)


class ModelLease:
    """One turn's claim on a model tag, released exactly once.

    Arguments:
        usage: The registry that issued the lease.
        tag: The canonical tag the lease counts against.
        on_release: Called once when the lease is released, after the claim is given
            back, or None.
    """

    def __init__(
        self, usage: ModelUsage, tag: str, on_release: Callable[[], None] | None = None
    ) -> None:
        self._usage = usage
        self._tag = tag
        self._released = False
        self._on_release = on_release

    @property
    def tag(self) -> str:
        """The canonical tag this lease holds."""
        return self._tag

    def release(self) -> None:
        """Give the claim back. Releasing a lease twice is a no-op."""
        if self._released:
            return
        self._released = True
        try:
            self._usage._release(self._tag)
        finally:
            if self._on_release is not None:
                self._on_release()


class ModelUsage:
    """Count the turns using each model tag, and let a caller wait for a tag to go idle."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._waiters: dict[str, list[asyncio.Future[None]]] = {}
        # Turns still holding a tag when it was unloaded anyway, per tag. Each one that
        # finishes afterwards is logged, since it may have loaded the model again.
        self._evicted: dict[str, int] = {}

    def acquire(self, tag: str, *, on_release: Callable[[], None] | None = None) -> ModelLease:
        """Count one more turn using ``tag``, returning the lease that ends it.

        Use this when the hold has to outlive the scope that took it (a streamed
        response whose body runs after the handler returns); otherwise prefer
        :meth:`hold`.

        Arguments:
            tag: The model tag the turn sends its requests to.
            on_release: Called once when the lease is released, however many times
                release is called (a live turn ends its mark on the background work
                queue this way), or None.

        Returns:
            The lease to release when the turn is done with the model.
        """
        key = canonical_tag(tag)
        self._counts[key] = self._counts.get(key, 0) + 1
        return ModelLease(self, key, on_release)

    @contextlib.asynccontextmanager
    async def hold(self, tag: str) -> AsyncIterator[None]:
        """Hold ``tag`` for the duration of the ``async with`` block.

        Arguments:
            tag: The model tag the turn sends its requests to.

        Yields:
            Nothing; the tag is held until the block exits, however it exits.
        """
        lease = self.acquire(tag)
        try:
            yield
        finally:
            lease.release()

    def in_use(self, tag: str) -> int:
        """Return how many turns are holding ``tag`` right now.

        Arguments:
            tag: The model tag.

        Returns:
            The number of live holds.
        """
        return self._counts.get(canonical_tag(tag), 0)

    async def wait_idle(self, tag: str, timeout: float) -> bool:
        """Wait until no turn holds ``tag``, for at most ``timeout`` seconds.

        Arguments:
            tag: The model tag.
            timeout: The longest to wait, in seconds.

        Returns:
            True when the tag went idle (or already was), False on timeout.
        """
        key = canonical_tag(tag)
        if self._counts.get(key, 0) == 0:
            return True
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(key, []).append(waiter)
        try:
            async with asyncio.timeout(timeout):
                await waiter
        except TimeoutError:
            return False
        finally:
            waiters = self._waiters.get(key)
            if waiters is not None and waiter in waiters:
                waiters.remove(waiter)
                if not waiters:
                    del self._waiters[key]
        return True

    def note_unloaded_while_in_use(self, tag: str) -> None:
        """Record that ``tag`` was unloaded while turns still held it.

        Each of those turns is logged when it ends, because any request it sent
        after the unload loaded the model back into memory.

        Arguments:
            tag: The model tag that was unloaded.
        """
        key = canonical_tag(tag)
        holders = self._counts.get(key, 0)
        if holders:
            self._evicted[key] = holders

    def _release(self, tag: str) -> None:
        """Drop one hold on ``tag`` and wake its waiters when it goes idle.

        Arguments:
            tag: The canonical tag the hold counted against.
        """
        remaining = self._counts.get(tag, 0) - 1
        evicted = self._evicted.get(tag, 0)
        if evicted:
            logger.warning(
                "a turn on %s finished after %s was unloaded; if it sent a request after "
                "the unload, the model was loaded again and stays resident",
                tag,
                tag,
            )
            if evicted > 1:
                self._evicted[tag] = evicted - 1
            else:
                del self._evicted[tag]
        if remaining > 0:
            self._counts[tag] = remaining
            return
        self._counts.pop(tag, None)
        for waiter in self._waiters.pop(tag, []):
            if not waiter.done():
                waiter.set_result(None)


# The process-wide registry every turn and every switch share.
model_usage = ModelUsage()
