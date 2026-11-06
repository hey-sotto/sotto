# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Regression tests for the Phase 6 -> main review findings (global memory).

Each test pins one confirmed finding so the gate catches a regression:
- #1 InMemoryMemoryStore is safe under concurrent readers and writers.
- #2 the retention sweep is actually driven on a cadence by the app lifespan.
- #5 an index upsert failure leaves no dangling row (add) and no stale row (update).
- #6 a per-project ``top_k`` override of 0 disables recall without embedding.

Findings #3 (dependency bounds), #4 (sentinel partition leak), #7 (project
existence on create/update), #8/#9 (docstring and helper style) are pinned in
pyproject.toml, test_memory_scope_leakage.py, test_memory_rest.py, and the source
docstrings respectively.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Sequence

import pytest

from orchestrator import main
from orchestrator.config import MemoryRetrievalConfig
from orchestrator.embedding import DeterministicEmbedder
from orchestrator.memory import (
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
    RetentionConfig,
    RetentionReport,
)
from orchestrator.memory_policy import MemoryOverrides, resolve_memory_retrieval_config
from orchestrator.memory_retrieval import MemoryRetriever
from orchestrator.vector_index import InMemoryVectorIndex

# --- #1 concurrency --------------------------------------------------------


def test_in_memory_store_survives_concurrent_readers_and_writers() -> None:
    """Concurrent add/delete/list never raise "dictionary changed size" (#1).

    Without the store's lock, a thread iterating ``self._rows`` while another adds
    or deletes can raise ``RuntimeError: dictionary changed size during iteration``.
    Writers and readers hammer the store in parallel; the test fails if any thread
    raises. The lock also makes it safe, so this passes deterministically once the
    store serializes its dict access.
    """
    store = InMemoryMemoryStore()
    errors: list[Exception] = []
    stop = threading.Event()

    def writer() -> None:
        try:
            while not stop.is_set():
                stored = store.add_memory(Memory(content="churn", scope=MemoryScope.GLOBAL))
                store.mark_used([stored.id], now=1.0)
                store.delete_memory(stored.id)
        except Exception as exc:  # surface any thread fault
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop.is_set():
                store.list_memories()
        except Exception as exc:  # surface any thread fault
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(4)]
    threads += [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    # A short, fixed window of contention is enough to trip an unguarded dict.
    stop_timer = threading.Timer(0.5, stop.set)
    stop_timer.start()
    for thread in threads:
        thread.join(timeout=5.0)
    stop.set()
    stop_timer.cancel()

    assert not errors, f"concurrent store access raised: {errors[0]!r}"


def test_concurrent_mark_used_does_not_drop_increments() -> None:
    """Racing use_count bumps under the lock never lose an update (#1)."""
    store = InMemoryMemoryStore()
    stored = store.add_memory(Memory(content="counted", scope=MemoryScope.GLOBAL))
    bumps_per_thread = 500
    threads = [
        threading.Thread(
            target=lambda: [store.mark_used([stored.id], now=1.0) for _ in range(bumps_per_thread)]
        )
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    reread = store.get_memory(stored.id)
    assert reread is not None
    assert reread.use_count == bumps_per_thread * len(threads)


# --- #2 retention sweep is scheduled ---------------------------------------


class _SpyStore(InMemoryMemoryStore):
    """A store that records each retention sweep it is asked to run."""

    def __init__(self) -> None:
        super().__init__()
        self.sweeps: list[float] = []

    def sweep_retention(self, now: float, config: RetentionConfig | None = None) -> RetentionReport:
        """Record the sweep time and delegate to the real sweep."""
        self.sweeps.append(now)
        return super().sweep_retention(now, config)


async def test_retention_loop_drives_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The background loop calls sweep_retention on the process store on a cadence (#2)."""
    spy = _SpyStore()
    monkeypatch.setattr(main, "memory_store", spy)

    task = asyncio.create_task(main._retention_sweep_loop(0.001))
    try:
        for _ in range(200):
            await asyncio.sleep(0.005)
            if spy.sweeps:
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert spy.sweeps, "the retention loop never ran a sweep"


async def test_retention_loop_survives_a_sweep_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing sweep is logged and the loop keeps running rather than dying (#2)."""

    class _FlakyStore(InMemoryMemoryStore):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def sweep_retention(
            self, now: float, config: RetentionConfig | None = None
        ) -> RetentionReport:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("first sweep blew up")
            return RetentionReport()

    flaky = _FlakyStore()
    monkeypatch.setattr(main, "memory_store", flaky)

    task = asyncio.create_task(main._retention_sweep_loop(0.001))
    try:
        for _ in range(200):
            await asyncio.sleep(0.005)
            if flaky.calls >= 2:
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert flaky.calls >= 2, "the loop stopped after a single sweep failure"


def test_app_has_a_lifespan_wired() -> None:
    """The app registers the sweeper lifespan, so retention runs in the service (#2)."""
    assert main.app.router.lifespan_context is not None


# --- #5 write-path atomicity -----------------------------------------------


class _BrokenIndex(InMemoryVectorIndex):
    """An index whose upsert fails, standing in for a backend fault mid-write."""

    def upsert(
        self,
        memory_id: str,
        embedding: Sequence[float],
        *,
        scope: MemoryScope,
        project_id: str | None,
    ) -> None:
        """Fail as a real vector backend would when the upsert cannot commit."""
        raise RuntimeError("vector backend rejected the upsert")


def test_add_rolls_back_when_the_index_upsert_fails() -> None:
    """A create whose index upsert fails persists no row, so none is unrecallable (#5)."""
    store = InMemoryMemoryStore(embedder=DeterministicEmbedder(), index=_BrokenIndex())

    with pytest.raises(RuntimeError, match="rejected the upsert"):
        store.add_memory(Memory(content="Never indexed.", scope=MemoryScope.GLOBAL))

    assert store.list_memories() == []


def test_update_leaves_the_prior_row_intact_when_the_index_upsert_fails() -> None:
    """An edit whose re-index fails leaves the prior row and its vector untouched (#5)."""
    embedder = DeterministicEmbedder()
    index = InMemoryVectorIndex()
    store = InMemoryMemoryStore(embedder=embedder, index=index)
    stored = store.add_memory(Memory(content="Original wording.", scope=MemoryScope.GLOBAL))

    # Now make the index reject the next upsert, then attempt a content edit.
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("vector backend rejected the upsert")

    index.upsert = _boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="rejected the upsert"):
        store.update_memory(stored.id, content="Edited wording.")

    # The durable row still holds the original content, not the half-applied edit.
    reread = store.get_memory(stored.id)
    assert reread is not None
    assert reread.content == "Original wording."


# --- #6 top_k=0 disables recall without embedding --------------------------


class _CountingEmbedder:
    """A DeterministicEmbedder that counts how often it is dialed."""

    model_id = "counting@1"

    def __init__(self) -> None:
        self._inner = DeterministicEmbedder()
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed and record the call so a wasted embed is observable."""
        self.calls += 1
        return self._inner.embed(list(texts))


def test_top_k_zero_override_disables_recall_without_embedding() -> None:
    """A per-project top_k override of 0 returns nothing and never embeds (#6)."""
    embedder = _CountingEmbedder()
    index = InMemoryVectorIndex()
    store = InMemoryMemoryStore(embedder=DeterministicEmbedder(), index=index)
    store.add_memory(Memory(content="A recallable fact.", scope=MemoryScope.GLOBAL))

    base = MemoryRetrievalConfig(enabled=True, top_k=6, min_similarity=0.0, token_budget=512)
    effective = resolve_memory_retrieval_config(base, MemoryOverrides(top_k=0))
    retriever = MemoryRetriever(embedder=embedder, index=index, store=store, config=base)

    assert retriever.recall("A recallable fact.", project_id=None, config=effective) == []
    # No embed round trip is wasted, and the index's positive-top_k guard never trips.
    assert embedder.calls == 0


class _ReportingStore(InMemoryMemoryStore):
    """A store whose every sweep returns one fixed report."""

    def __init__(self, report: RetentionReport) -> None:
        super().__init__()
        self.report = report
        self.calls = 0

    def sweep_retention(self, now: float, config: RetentionConfig | None = None) -> RetentionReport:
        """Count the sweep and return the fixed report."""
        self.calls += 1
        return self.report


async def _sweep_once(store: _ReportingStore) -> None:
    """Run the retention loop until it has handled at least one sweep of ``store``.

    The store counts a sweep in its worker thread, before the loop has seen the
    result. The loop starts a second sweep only after it handled the first, so
    waiting for two calls guarantees the first result (and any memo clear it
    caused) is done before the cancel.
    """
    task = asyncio.create_task(main._retention_sweep_loop(0.001))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if store.calls >= 2:
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert store.calls >= 2, "the retention loop never handled a sweep"


@pytest.fixture
def recall_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run with memory recall on, so a turn's note can carry a memory."""
    monkeypatch.setattr(main, "_memory_retriever", object())


def _remember_a_note() -> None:
    """Put one note in the production turn-note memo, as an open chat's turn would."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES
    from orchestrator.turn_notes import turn_note_key

    _DEFAULT_TURN_NOTES.put(turn_note_key("chat-1", 0, "when?"), "[Sotto: note]")


@pytest.mark.usefixtures("recall_on")
@pytest.mark.parametrize(
    "report",
    [RetentionReport(soft_deleted=1), RetentionReport(cap_evicted=2)],
    ids=["expired", "evicted"],
)
async def test_a_sweep_that_removes_a_memory_clears_the_turn_note_memo(
    monkeypatch: pytest.MonkeyPatch, report: RetentionReport
) -> None:
    """An expired or evicted memory must not keep riding an open chat's earlier notes."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES

    store = _ReportingStore(report)
    monkeypatch.setattr(main, "memory_store", store)
    _remember_a_note()

    await _sweep_once(store)

    assert len(_DEFAULT_TURN_NOTES) == 0


async def test_a_sweep_with_recall_off_keeps_the_turn_note_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With recall off no note carries a memory, so an expiry changes none."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES

    store = _ReportingStore(RetentionReport(soft_deleted=1))
    monkeypatch.setattr(main, "memory_store", store)
    monkeypatch.setattr(main, "_memory_retriever", None)
    _remember_a_note()

    await _sweep_once(store)

    assert len(_DEFAULT_TURN_NOTES) == 1


@pytest.mark.usefixtures("recall_on")
async def test_a_sweep_that_removes_no_memory_keeps_the_turn_note_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sweep that only purges old tombstones (already out of recall) changes no note."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES

    store = _ReportingStore(RetentionReport(hard_deleted=3))
    monkeypatch.setattr(main, "memory_store", store)
    _remember_a_note()

    await _sweep_once(store)

    assert len(_DEFAULT_TURN_NOTES) == 1


@pytest.mark.usefixtures("recall_on")
async def test_a_sweep_that_raises_clears_the_turn_note_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sweep that fails may already have committed soft-deletes, so the memo goes too."""
    from orchestrator.agent import _DEFAULT_TURN_NOTES

    class _CommittedThenFailed(InMemoryMemoryStore):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def sweep_retention(
            self, now: float, config: RetentionConfig | None = None
        ) -> RetentionReport:
            self.calls += 1
            raise RuntimeError("cap eviction failed after the expiry pass committed")

    store = _CommittedThenFailed()
    monkeypatch.setattr(main, "memory_store", store)
    _remember_a_note()

    await _sweep_once(store)  # type: ignore[arg-type]

    assert len(_DEFAULT_TURN_NOTES) == 0


@pytest.mark.usefixtures("recall_on")
async def test_a_cancel_during_a_sweep_keeps_the_turn_note_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shutdown cancel that lands while a sweep runs in its thread forgets nothing.

    The sweep's report never reached the loop, so nothing says a memory left recall.
    """
    from orchestrator.agent import _DEFAULT_TURN_NOTES

    started = threading.Event()
    release = threading.Event()

    class _SlowStore(InMemoryMemoryStore):
        def sweep_retention(
            self, now: float, config: RetentionConfig | None = None
        ) -> RetentionReport:
            started.set()
            release.wait(5)
            return RetentionReport()

    monkeypatch.setattr(main, "memory_store", _SlowStore())
    _remember_a_note()

    task = asyncio.create_task(main._retention_sweep_loop(0.001))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if started.is_set():
                break
        assert started.is_set(), "the retention loop never started a sweep"
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    finally:
        release.set()

    assert len(_DEFAULT_TURN_NOTES) == 1
