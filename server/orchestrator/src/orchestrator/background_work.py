# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Background model work that yields to live turns.

Sotto serves one local model, and Ollama answers one request at a time. Work the
owner did not ask for right now (note extraction, a project's prompt pre-warm)
must never delay a turn the owner is waiting on. So that work goes through this
queue, which runs one job at a time, only while no live turn is using the model,
and only after the model has been free of live turns for ``IDLE_GRACE_S`` seconds
(a follow-up message usually lands within a couple of seconds of a reply).

A live turn marks itself with :meth:`BackgroundModelWork.turn_started` when it
takes the model lease and :meth:`BackgroundModelWork.turn_finished` when it gives
the lease back. A turn that starts while a job runs cancels the job and puts it
back at the front of the queue, so it reruns from the start once the model is free
again. A job must therefore be safe to cancel at any ``await`` and safe to run
again (a warm sends the same prompt; an extraction reads past its own watermark).

Jobs are keyed. Submitting a job under a key that is already waiting replaces the
waiting job in place, so a burst of note edits warms a project once, not once per
edit. Nothing runs while the orchestrator is locked (a panic, or store encryption
on with no key delivered yet): the stores are closed or unreadable then, and the
jobs wait for the unlock.

The queue is plain bookkeeping on the event loop. The process singleton is
:data:`background_work`; the app lifespan starts and closes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable

from orchestrator import crypto, panic

logger = logging.getLogger(__name__)

# Seconds with no live turn before a background job may start.
IDLE_GRACE_S = 2.0

type Job = Callable[[], Awaitable[None]]


def _store_locked() -> bool:
    """Whether the stores cannot be read: a panic lock, or encryption on with no key.

    Returns:
        True while background work must not start.
    """
    return panic.is_locked() or (crypto.encryption_enabled() and not crypto.is_unlocked())


class BackgroundModelWork:
    """A keyed queue of model jobs, run one at a time, that yields to live turns.

    Arguments:
        idle_grace_s: Seconds with no live turn before a job may start.
    """

    def __init__(self, *, idle_grace_s: float = IDLE_GRACE_S) -> None:
        self.idle_grace_s = idle_grace_s
        self._pending: OrderedDict[str, Job] = OrderedDict()
        self._live = 0
        self._idle_since = time.monotonic()
        # The job running now: its key, the job itself (to requeue it), and its task.
        self._running: tuple[str, Job, asyncio.Task[None]] | None = None
        self._worker: asyncio.Task[None] | None = None
        # Set on anything that may let the worker start a job sooner. Created by
        # start(), so it belongs to the loop the worker runs on.
        self._changed: asyncio.Event | None = None

    @property
    def live_turns(self) -> int:
        """The number of live turns using the model right now."""
        return self._live

    def is_running(self) -> bool:
        """Whether the worker is started and not closed.

        Returns:
            True between :meth:`start` and :meth:`aclose`.
        """
        return self._worker is not None and not self._worker.done()

    def pending_keys(self) -> list[str]:
        """Return the keys of the waiting jobs, in the order they will run.

        Returns:
            The waiting keys, front of the queue first.
        """
        return list(self._pending)

    def running_key(self) -> str | None:
        """Return the key of the job running now, or None.

        Returns:
            The running job's key, or None when no job is running.
        """
        return self._running[0] if self._running is not None else None

    def submit(self, key: str, job: Job) -> None:
        """Queue ``job`` under ``key``, replacing a waiting job with the same key.

        A replaced job keeps its place in the queue. A job with the same key that is
        already running is not touched; the new one runs after it.

        Arguments:
            key: Names the work, so a newer request for the same work replaces it.
            job: Builds and awaits the work; called once per run.
        """
        self._pending[key] = job
        self._notify()

    def turn_started(self) -> None:
        """Mark a live turn as using the model, cancelling the running job.

        The cancelled job goes back to the front of the queue, unless a newer job
        was submitted under its key meanwhile, in which case that one moves to the
        front instead.
        """
        self._live += 1
        running = self._running
        if running is not None:
            key, job, task = running
            if not task.done():
                task.cancel()
                self._pending.setdefault(key, job)
                self._pending.move_to_end(key, last=False)
        self._notify()

    def turn_finished(self) -> None:
        """Mark a live turn as done with the model, starting the idle grace."""
        if self._live == 0:
            logger.warning("a live turn finished that never started; ignoring it")
            return
        self._live -= 1
        if self._live == 0:
            self._idle_since = time.monotonic()
        self._notify()

    @contextlib.asynccontextmanager
    async def live_turn(self) -> AsyncIterator[None]:
        """Mark a live turn for the duration of the ``async with`` block.

        Yields:
            Nothing; the turn ends when the block exits, however it exits.
        """
        self.turn_started()
        try:
            yield
        finally:
            self.turn_finished()

    def start(self) -> None:
        """Start the worker on the running event loop. Starting twice is a no-op."""
        if self.is_running():
            return
        self._changed = asyncio.Event()
        self._idle_since = time.monotonic()
        self._worker = asyncio.create_task(self._work(), name="background model work")

    async def aclose(self) -> None:
        """Stop the worker, cancel the running job, and drop the waiting ones.

        Safe to call more than once, and on a queue that never started.
        """
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
        self._pending.clear()
        self._changed = None

    def _notify(self) -> None:
        """Wake the worker so it re-reads the queue and the live-turn count."""
        if self._changed is not None:
            self._changed.set()

    def _delay(self) -> float | None:
        """Return how long the worker should wait before trying again.

        Returns:
            0 when a job may start now, the seconds left otherwise, or None to wait
            for the next change (no job waiting, or a live turn running).
        """
        if not self._pending or self._live:
            return None
        if _store_locked():
            # Nothing announces an unlock here, so look again after a grace.
            return self.idle_grace_s
        return max(0.0, self._idle_since + self.idle_grace_s - time.monotonic())

    async def _next_job(self) -> tuple[str, Job]:
        """Wait until a job may start, then take it off the front of the queue.

        Returns:
            The key and the job to run.
        """
        changed = self._changed
        assert changed is not None  # set by start()
        while True:
            changed.clear()
            delay = self._delay()
            if delay == 0:
                return self._pending.popitem(last=False)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(delay):
                    await changed.wait()

    async def _work(self) -> None:
        """Run the queued jobs one at a time until cancelled."""
        while True:
            key, job = await self._next_job()
            task: asyncio.Task[None] = asyncio.create_task(_call(job), name=f"background job {key}")
            self._running = (key, job, task)
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                task.cancel()
                # Wait for the job to unwind, but never let it hold the close up.
                await asyncio.wait({task}, timeout=1.0)
                if not task.done():
                    logger.warning("background job %s ignored its cancel at shutdown", key)
                raise
            finally:
                self._running = None
            self._settle(key, job, task)

    def _settle(self, key: str, job: Job, task: asyncio.Task[None]) -> None:
        """Log how a finished job ended, and drop a requeue it no longer needs.

        Arguments:
            key: The job's key.
            job: The job that ran.
            task: Its finished task.
        """
        if task.cancelled():
            logger.debug("background job %s yielded to a live turn", key)
            return
        # A job that finished before the cancel of a racing turn landed was requeued
        # anyway; it already did its work, so drop that copy.
        if self._pending.get(key) is job:
            del self._pending[key]
        error = task.exception()
        if error is not None:
            logger.warning("background job %s failed", key, exc_info=error)


async def _call(job: Job) -> None:
    """Await one run of ``job``, so it can be wrapped in a task.

    Arguments:
        job: The job to run.
    """
    await job()


# The process-wide queue every live turn and every background job share.
background_work = BackgroundModelWork()
