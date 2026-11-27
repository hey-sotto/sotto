# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Background model work that yields to live turns.

Sotto serves one local model, and Ollama answers one request at a time. Work the
owner did not ask for right now (note extraction, a project's prompt pre-warm)
must never delay a turn the owner is waiting on. So that work goes through this
queue, which runs one job at a time, only while no live turn is using the model,
and only after the model has been free of live turns for ``IDLE_GRACE_S`` seconds
(a follow-up message usually lands within a couple of seconds of a reply).

A live turn marks itself with :meth:`BackgroundModelWork.turn_started` and ends
with :meth:`BackgroundModelWork.turn_finished`. A text turn is live from the moment
it takes the model lease until it gives the lease back; a voice turn from the start
of its stream (before speech recognition and recall) to its end; a model switch for
its whole run; the startup pin until it ends; and a prompt-cache anchor while it runs.
Anything that marks a turn cancels the running job and puts it back at the front of
the queue, so it reruns from the start once the model is free again. A job must
therefore be safe to cancel at any ``await`` and safe to run again (a warm sends the
same prompt; an extraction reads past its own watermark).

A job reads the model in use (``main.selected_model()``) and takes its
``model_usage`` lease in the same step **when it runs**, never when it is
submitted: a switch preempts the running job, and the requeued job must rerun on the
new model rather than load the old one back. A job is not a live turn and never
calls :meth:`BackgroundModelWork.turn_started` itself.

Jobs are keyed. Submitting a job under a key that is already waiting replaces the
waiting job in place, so a burst of note edits warms a project once, not once per
edit. Submitting under the key of the job that is running queues a fresh run after
it, even with the same function. A job submitted with ``low_priority`` (the
re-anchor that follows an extraction) runs only once no normal job is waiting; the
same key submitted at normal priority lifts it, and a low-priority resubmission
never lowers a waiting normal job. Nothing runs while the orchestrator is locked (a
panic, or store encryption on with no key delivered yet): the stores are closed or
unreadable then, and the jobs wait for the unlock. A panic lock also stops the job
that is running (:meth:`BackgroundModelWork.pause_for_panic`, a panic closer), and
the idle grace starts again when the lock clears.

A cancel stops a job at its next ``await``, but it cannot stop a store call
already running in a worker thread: that thread finishes on its own. A job therefore
makes its store calls through :func:`store_call`, which tracks each thread, so a
panic pause waits (inside its bound) for a write already started before the stores
close.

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
from dataclasses import dataclass, field
from typing import Any

from orchestrator import key_rotation, panic

logger = logging.getLogger(__name__)

# Seconds with no live turn before a background job may start.
IDLE_GRACE_S = 2.0

# The longest a panic lock waits for the running job to unwind before the store
# closers run anyway.
PANIC_PAUSE_WAIT_S = 2.0

# The longest a close waits for the running job to unwind after cancelling it.
_CLOSE_WAIT_S = 1.0

# Why a running job was cancelled, as its log line says it.
_LIVE_TURN = "yielded to a live turn"
_PANIC_LOCK = "stopped for a panic lock"

type Job = Callable[[], Awaitable[None]]


@dataclass(eq=False)
class _Entry:
    """One submission of a job. Each submit makes a new one, even for the same job.

    Arguments:
        job: The job to run.
        low_priority: Whether it waits until no normal job is waiting.
    """

    job: Job
    low_priority: bool = False


@dataclass(eq=False)
class _Running:
    """The job the worker is running now.

    Arguments:
        key: The job's key.
        entry: The submission being run (requeued as itself when preempted).
        task: The task running it.
        stopped_for: Why it was cancelled, once it has been, else None.
    """

    key: str
    entry: _Entry
    task: asyncio.Task[None]
    stopped_for: str | None = field(default=None)


def store_locked() -> bool:
    """Whether the stores cannot be used: a panic lock, encryption on with no key, or a rotation.

    Delegates to :func:`orchestrator.panic.is_locked` for the first two. A key rotation
    (issue #468) rewrites every sealed value under one transaction, so no job may read or
    write a store until it ends.

    Returns:
        True while background work must not start.
    """
    return panic.is_locked() or key_rotation.in_progress()


# The store calls jobs have started in worker threads and that have not returned,
# so a panic pause can wait for a write a cancel could not stop.
_store_threads: set[asyncio.Task[Any]] = set()


async def store_call[T](fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run a blocking store call on a worker thread, tracked for a panic pause.

    Like :func:`asyncio.to_thread`, but the thread's task is shielded from the
    caller's cancel and kept in a process-wide set until the call returns, so
    :meth:`BackgroundModelWork.pause_for_panic` can wait for it. A cancelled caller
    stops waiting at once; the call itself always runs to its end.

    Arguments:
        fn: The blocking call.
        *args: Its positional arguments.
        **kwargs: Its keyword arguments.

    Returns:
        What ``fn`` returned.
    """
    task: asyncio.Task[T] = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    _store_threads.add(task)
    task.add_done_callback(_store_call_done)
    return await asyncio.shield(task)


async def wait_store_calls() -> None:
    """Wait for every tracked background store call on this loop to return.

    Unlike the panic pause this has no time limit of its own; the caller bounds it.
    A key rotation (issue #468) uses it so no job is still writing when it rewrites.
    """
    loop = asyncio.get_running_loop()
    while True:
        threads = {t for t in _store_threads if not t.done() and t.get_loop() is loop}
        if not threads:
            return
        await asyncio.wait(threads)


def _store_call_done(task: asyncio.Task[Any]) -> None:
    """Forget a finished store call, reading its outcome so none goes unretrieved.

    Arguments:
        task: The finished store call.
    """
    _store_threads.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.debug("a background store call failed", exc_info=task.exception())


def _on_loop(loop: asyncio.AbstractEventLoop) -> bool:
    """Whether the caller runs on ``loop``'s own thread, inside it.

    Arguments:
        loop: The worker's event loop.

    Returns:
        True when ``loop`` is the event loop running in this thread.
    """
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


class BackgroundModelWork:
    """A keyed queue of model jobs, run one at a time, that yields to live turns.

    Arguments:
        idle_grace_s: Seconds with no live turn before a job may start.
    """

    def __init__(self, *, idle_grace_s: float = IDLE_GRACE_S) -> None:
        self.idle_grace_s = idle_grace_s
        self._pending: OrderedDict[str, _Entry] = OrderedDict()
        self._live = 0
        self._idle_since = time.monotonic()
        self._running: _Running | None = None
        self._worker: asyncio.Task[None] | None = None
        # The loop the worker runs on, so a panic on another thread can reach it.
        self._loop: asyncio.AbstractEventLoop | None = None
        # Set on anything that may let the worker start a job sooner. Created by
        # start(), so it belongs to the loop the worker runs on.
        self._changed: asyncio.Event | None = None
        # Whether the worker last saw the store locked, so it can restart the grace
        # when the lock clears.
        self._saw_lock = False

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
            The waiting keys, front of the queue first: the normal jobs, then the
            low-priority ones.
        """
        normal = [key for key, entry in self._pending.items() if not entry.low_priority]
        low = [key for key, entry in self._pending.items() if entry.low_priority]
        return normal + low

    def running_key(self) -> str | None:
        """Return the key of the job running now, or None.

        Returns:
            The running job's key, or None when no job is running.
        """
        return self._running.key if self._running is not None else None

    def submit(self, key: str, job: Job, *, low_priority: bool = False) -> None:
        """Queue ``job`` under ``key``, replacing a waiting job with the same key.

        A replaced job keeps its place in the queue. A job with the same key that is
        already running is not touched; this submission runs after it, even when it
        is the same function. A low-priority job runs only when no normal job is
        waiting. Replacing a waiting job keeps the higher of the two priorities.

        Safe to call from any thread: a sync route runs on a worker thread, so from
        there the submission is handed to the worker's event loop.

        Arguments:
            key: Names the work, so a newer request for the same work replaces it.
            job: Builds and awaits the work; called once per run.
            low_priority: Whether it waits until no normal job is waiting.
        """
        loop = self._loop
        if loop is not None and not loop.is_closed() and not _on_loop(loop):
            loop.call_soon_threadsafe(self._enqueue, key, job, low_priority)
            return
        self._enqueue(key, job, low_priority)

    def _enqueue(self, key: str, job: Job, low_priority: bool = False) -> None:
        """Queue ``job`` under ``key`` and wake the worker. Runs on the worker's loop.

        Arguments:
            key: Names the work.
            job: Builds and awaits the work.
            low_priority: Whether it waits until no normal job is waiting.
        """
        waiting = self._pending.get(key)
        if waiting is not None and not waiting.low_priority:
            low_priority = False
        self._pending[key] = _Entry(job, low_priority)
        self._notify()

    def take_pending(self, where: Callable[[str], bool]) -> list[tuple[str, Job, bool]]:
        """Remove the waiting jobs whose key matches and hand them back. A running job stays.

        Call it on the worker's loop (or before the worker starts), like every other
        change to the queue but :meth:`submit`.

        Arguments:
            where: Picks the keys to take.

        Returns:
            Each job taken as ``(key, job, low_priority)``, in the order it would
            have run.
        """
        taken: list[tuple[str, Job, bool]] = []
        for key in self.pending_keys():
            if where(key):
                entry = self._pending.pop(key)
                taken.append((key, entry.job, entry.low_priority))
        return taken

    def discard_pending(self, where: Callable[[str], bool] | None = None) -> list[str]:
        """Drop waiting jobs, every one or those whose key matches. A running job stays.

        Arguments:
            where: Picks the keys to drop, or None to drop every waiting job.

        Returns:
            The keys dropped.
        """
        return [key for key, _job, _low in self.take_pending(where or (lambda _key: True))]

    def turn_started(self) -> None:
        """Mark a live turn as using the model, cancelling the running job.

        The cancelled job goes back to the front of the queue, unless a newer job
        was submitted under its key meanwhile, in which case that one moves to the
        front instead.
        """
        self._live += 1
        self._preempt(_LIVE_TURN)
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

    def pause_for_panic(self) -> None:
        """Stop the running job for a panic lock, before the stores close.

        Safe to call from any thread. :func:`orchestrator.panic.lock` runs its
        closers on a worker thread; from there this cancels the running job on the
        event loop, puts it back at the front of the queue, and blocks (up to
        :data:`PANIC_PAUSE_WAIT_S`) until it has unwound and every store call it
        started in a worker thread (:func:`store_call`) has returned, so it writes
        nothing to a store the lock is closing. Called on the loop itself it cannot
        wait, and only cancels. No new job starts while locked, and after the unlock the worker
        waits a whole idle grace before it starts one.
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._preempt(_PANIC_LOCK)
            return
        if not loop.is_running():
            return
        stopped = asyncio.run_coroutine_threadsafe(self._stop_for_panic(), loop)
        try:
            stopped.result(timeout=PANIC_PAUSE_WAIT_S)
        except TimeoutError:
            stopped.cancel()
            logger.warning("a background job was still stopping when the panic lock went on")

    async def _stop_for_panic(self) -> None:
        """Cancel and requeue the running job, then wait for it and its store calls."""
        running = self._running
        self._preempt(_PANIC_LOCK)
        if running is not None:
            await asyncio.wait({running.task})
        # A cancel unwinds the job at once, but a store call already in its thread
        # keeps running; wait for it so the lock never closes a store mid-write.
        loop = asyncio.get_running_loop()
        threads = {t for t in _store_threads if not t.done() and t.get_loop() is loop}
        if threads:
            await asyncio.wait(threads)

    def start(self) -> None:
        """Start the worker on the running event loop. Starting twice is a no-op."""
        if self.is_running():
            return
        self._loop = asyncio.get_running_loop()
        self._changed = asyncio.Event()
        self._idle_since = time.monotonic()
        self._saw_lock = False
        self._worker = asyncio.create_task(self._work(), name="background model work")

    async def aclose(self) -> None:
        """Stop the worker, cancel the running job, and drop the waiting ones.

        Safe to call more than once, and on a queue that never started. A cancel
        aimed at the caller while it waits is raised again once the queue is closed.
        """
        worker = self._worker
        self._worker = None
        try:
            if worker is not None:
                worker.cancel()
                try:
                    await worker
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
        finally:
            self.discard_pending()
            self._changed = None
            self._loop = None

    def _preempt(self, reason: str) -> None:
        """Cancel the running job and put its submission back at the front.

        A newer submission under the same key, if one arrived while it ran, keeps
        its place at the front instead.

        Arguments:
            reason: Why it was cancelled, for its log line.
        """
        running = self._running
        if running is None or running.task.done():
            return
        if running.stopped_for is None:
            running.stopped_for = reason
        running.task.cancel()
        self._pending.setdefault(running.key, running.entry)
        self._pending.move_to_end(running.key, last=False)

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
        if store_locked():
            # Nothing announces an unlock here, so look again after a grace.
            self._saw_lock = True
            return self.idle_grace_s
        if self._saw_lock:
            # The lock just cleared: give the owner's first turn a whole grace.
            self._saw_lock = False
            self._idle_since = time.monotonic()
        return max(0.0, self._idle_since + self.idle_grace_s - time.monotonic())

    async def _next_job(self) -> tuple[str, _Entry]:
        """Wait until a job may start, then take it off the front of the queue.

        Returns:
            The key and the submission to run.
        """
        changed = self._changed
        assert changed is not None  # set by start()
        while True:
            changed.clear()
            delay = self._delay()
            if delay == 0:
                key = self.pending_keys()[0]
                return key, self._pending.pop(key)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(delay):
                    await changed.wait()

    async def _work(self) -> None:
        """Run the queued jobs one at a time until cancelled."""
        while True:
            key, entry = await self._next_job()
            task: asyncio.Task[None] = asyncio.create_task(
                _call(entry.job), name=f"background job {key}"
            )
            running = self._running = _Running(key, entry, task)
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                task.cancel()
                # Wait for the job to unwind, but never let it hold the close up.
                await asyncio.wait({task}, timeout=_CLOSE_WAIT_S)
                if not task.done():
                    logger.warning("background job %s ignored its cancel at shutdown", key)
                raise
            finally:
                self._running = None
            self._settle(running)

    def _settle(self, running: _Running) -> None:
        """Log how a finished job ended, and drop a requeue it no longer needs.

        Arguments:
            running: The job that ran, with its finished task.
        """
        key, task = running.key, running.task
        if task.cancelled():
            if running.stopped_for is None:
                logger.warning("background job %s cancelled itself; it will not run again", key)
            else:
                logger.info("background job %s %s; it will run again", key, running.stopped_for)
            return
        # A job that finished before a preempting cancel landed was requeued anyway;
        # it already did its work, so drop that copy. Only that very submission: a
        # new submit made while it ran is a new request and still runs.
        if self._pending.get(key) is running.entry:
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
