# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The memory store's write-path embedding and vector index (memory.md sections 1, 2, 3.6).

The management CRUD is embedding-agnostic on its own, but a stored memory is only
recallable once its content is embedded into the shared vector index, and a
forgotten memory must leave no vector behind. These tests exercise the
:class:`~orchestrator.memory.InMemoryMemoryStore` composed with an
:class:`~orchestrator.embedding.Embedder` and a
:class:`~orchestrator.vector_index.VectorIndex`: create embeds and indexes, a
content edit re-embeds, a scope move re-partitions, and delete (and the retention
sweep's soft-delete) drop the vector so it can no longer surface in a query.

The store keeps its plain, index-free behavior when no embedder is wired, so the
existing CRUD and contract tests are unaffected; only the composed path indexes.
"""

from __future__ import annotations

import pytest

from orchestrator.embedding import DeterministicEmbedder
from orchestrator.memory import (
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
    RetentionConfig,
)
from orchestrator.vector_index import InMemoryVectorIndex


def _indexed_store() -> tuple[InMemoryMemoryStore, InMemoryVectorIndex, DeterministicEmbedder]:
    """Build a store wired to a fresh in-memory embedder and vector index."""
    embedder = DeterministicEmbedder()
    index = InMemoryVectorIndex()
    return InMemoryMemoryStore(embedder=embedder, index=index), index, embedder


def _indexed_ids(index: InMemoryVectorIndex, memory: Memory) -> list[str]:
    """Return the ids the index returns for a query at ``memory``'s own content.

    The deterministic embedder maps identical text to an identical vector, so a
    query built from a memory's own content ranks that memory's vector first when
    it is present, and returns nothing (empty) when the vector has been removed.
    """
    embedder = DeterministicEmbedder()
    vector = embedder.embed([memory.content])[0]
    hits = index.query(vector, project_id=memory.project_id, top_k=50)
    return [hit.memory_id for hit in hits]


def _self_similarity(index: InMemoryVectorIndex, text: str, project_id: str | None) -> float:
    """Return the similarity of the top hit for ``text``'s own vector, or 0.0.

    The deterministic embedder maps identical text to an identical unit vector, so
    a vector that was indexed from exactly ``text`` scores ~1.0, while a vector
    indexed from different text scores strictly below 1.0. This distinguishes
    "the index holds this exact content" from merely "a neighbor exists".
    """
    embedder = DeterministicEmbedder()
    vector = embedder.embed([text])[0]
    hits = index.query(vector, project_id=project_id, top_k=1)
    return hits[0].similarity if hits else 0.0


def test_add_embeds_and_indexes() -> None:
    """A create embeds the content and upserts a vector under the row's scope."""
    store, index, embedder = _indexed_store()

    stored = store.add_memory(Memory(content="Prefers metric units.", scope=MemoryScope.GLOBAL))

    # The store records which model produced the stored vector (spec section 1.1).
    assert stored.embedding_model == embedder.model_id
    assert stored.id in _indexed_ids(index, stored)


def test_add_without_embedder_does_not_index() -> None:
    """The plain store keeps its index-free behavior and leaves the model empty."""
    store = InMemoryMemoryStore()

    stored = store.add_memory(Memory(content="A fact.", scope=MemoryScope.GLOBAL))

    assert stored.embedding_model == ""


def test_embedder_without_index_is_rejected() -> None:
    """An embedder and index must be wired together or not at all."""
    with pytest.raises(ValueError, match="together"):
        InMemoryMemoryStore(embedder=DeterministicEmbedder())


def test_index_without_embedder_is_rejected() -> None:
    """A lone index has nothing to fill it, so it is rejected symmetrically."""
    with pytest.raises(ValueError, match="together"):
        InMemoryMemoryStore(index=InMemoryVectorIndex())


def test_update_content_reembeds_and_reindexes() -> None:
    """Editing content re-embeds, records the model, and re-upserts the vector."""
    store, index, embedder = _indexed_store()
    stored = store.add_memory(Memory(content="Old wording.", scope=MemoryScope.GLOBAL))

    updated = store.update_memory(stored.id, content="Totally new wording.")

    # A content edit re-embeds inline, so the model is recorded, not blanked.
    assert updated.embedding_model == embedder.model_id
    # The stored vector now matches the new content exactly, and no longer the old.
    assert _self_similarity(index, "Totally new wording.", None) == pytest.approx(1.0)
    assert _self_similarity(index, "Old wording.", None) < 1.0


def test_update_scope_repartitions_the_vector() -> None:
    """Moving a memory into a project re-partitions its vector to that project."""
    store, index, _ = _indexed_store()
    stored = store.add_memory(Memory(content="Was global.", scope=MemoryScope.GLOBAL))

    moved = store.update_memory(stored.id, scope=MemoryScope.PROJECT, project_id="proj-work")

    # A no-project chat (project_id=None) sees only global memories, so the moved
    # row must have left the global partition it was indexed under.
    embedder = DeterministicEmbedder()
    vector = embedder.embed([moved.content])[0]
    global_hits = [hit.memory_id for hit in index.query(vector, project_id=None, top_k=50)]
    project_hits = [hit.memory_id for hit in index.query(vector, project_id="proj-work", top_k=50)]
    assert moved.id not in global_hits
    assert moved.id in project_hits


def test_update_pinned_only_leaves_the_index_untouched() -> None:
    """A pin toggle changes no content or scope, so the vector is not touched."""
    store, index, _ = _indexed_store()
    stored = store.add_memory(Memory(content="Keep me.", scope=MemoryScope.GLOBAL))

    pinned = store.update_memory(stored.id, pinned=True)

    assert pinned.pinned is True
    assert pinned.id in _indexed_ids(index, stored)


def test_delete_removes_the_vector() -> None:
    """Forgetting a memory drops both the row and its vector (spec section 3.6)."""
    store, index, _ = _indexed_store()
    stored = store.add_memory(Memory(content="Forget me.", scope=MemoryScope.GLOBAL))
    assert stored.id in _indexed_ids(index, stored)

    store.delete_memory(stored.id)

    assert store.get_memory(stored.id) is None
    assert stored.id not in _indexed_ids(index, stored)


class _BrokenEmbedder:
    """An embedder whose backend is down: every embed raises."""

    model_id = "broken@1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Fail as a live backend would when it is unreachable."""
        raise RuntimeError("embedding backend unreachable")


def test_add_with_a_failing_embedder_leaves_no_dangling_row() -> None:
    """A create whose embed fails persists nothing, so no unrecallable row lingers."""
    index = InMemoryVectorIndex()
    store = InMemoryMemoryStore(embedder=_BrokenEmbedder(), index=index)

    with pytest.raises(RuntimeError, match="unreachable"):
        store.add_memory(Memory(content="Never stored.", scope=MemoryScope.GLOBAL))

    assert store.list_memories() == []


def test_retention_soft_delete_removes_the_vector() -> None:
    """A retention soft-delete pulls the vector so it can no longer be recalled (spec 3.4)."""
    store, index, _ = _indexed_store()
    # A never-used row older than the idle threshold is a soft-delete candidate.
    old = Memory(content="Ancient note.", scope=MemoryScope.GLOBAL, created_at=0.0)
    stored = store.add_memory(old)
    assert stored.id in _indexed_ids(index, stored)

    now = RetentionConfig().retention_idle_days * 86400.0 + 1.0
    report = store.sweep_retention(now)

    assert report.soft_deleted == 1
    assert stored.id not in _indexed_ids(index, stored)
