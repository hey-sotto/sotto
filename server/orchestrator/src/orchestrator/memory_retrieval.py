# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Request-time memory recall and prompt injection (docs/specs/memory.md section 6).

This module is the *recall* side of global memory: given the text a turn is about,
it embeds the query, runs the scope-filtered nearest-neighbor search, applies the
normalized-similarity floor and the token budget, and hands the surviving memories
back as plain strings for the prompt assembler's ``## Memory`` block. It composes
the three foundations laid earlier rather than owning any of them: the
:class:`~orchestrator.embedding.Embedder` that turns text into a vector (issue #80),
the :class:`~orchestrator.vector_index.VectorIndex` that owns the load-bearing scope
pre-filter (issue #80, spec section 2), and the
:class:`~orchestrator.memory.MemoryStore` that holds the durable rows (issue #62).

Three properties are contract, not convenience:

- **The scope boundary is the index's, applied before the top-k cut.** Recall never
  re-derives visibility; it trusts :meth:`VectorIndex.query`, which pre-filters so a
  forbidden project's memory can never occupy a slot (spec section 2.2). The
  adversarial scope-leakage test (issue #81) gates that boundary directly.
- **Only the injected rows are marked used.** Marking happens after the token-budget
  cut (spec section 6), so a memory dropped by the budget is not credited with a use
  it never got.
- **The master switch is honored first.** When ``memory.enabled`` is off (the Phase 6
  default), recall returns nothing and never dials the embedder, so an opt-out costs
  no model round trip.

The whole path is best-effort context: a memory that has vanished from the store
between the index write and this read is skipped rather than raised on, because a
recall miss must never break the reply the user actually asked for.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from orchestrator.config import MemoryRetrievalConfig
from orchestrator.embedding import Embedder
from orchestrator.memory import MemoryHit, MemoryStore
from orchestrator.store import ProjectId
from orchestrator.vector_index import VectorIndex

# Fallback characters-per-token divisor for the injection budget (spec section 5:
# "fall back to a 4-chars-per-token estimate and round up"). The turn's real
# tokenizer is not on this synchronous path, so the estimate stands in; it only
# needs to be a stable, conservative bound on the injected text size.
_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Estimate a string's token count at 4 chars per token, rounded up.

    The spec's fallback when the active tokenizer is unavailable (section 5). Round
    up so a short string still costs a whole token and the budget is never
    under-counted.

    Arguments:
        text: The text to size.

    Returns:
        The estimated token count, at least 0 for the empty string.
    """
    return (len(text) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN


@dataclass(slots=True)
class MemoryRetriever:
    """Recall durable memories for a turn and mark the injected ones used.

    Composes an embedder, a vector index, and a memory store behind one call so the
    request path depends on a single seam. All three are injected, so the retriever
    runs against the network-free doubles in tests exactly as it does against the
    live backends in production.

    Arguments:
        embedder: Turns the query text into an L2-normalized vector.
        index: The scope-pre-filtered nearest-neighbor index (spec section 2).
        store: The durable memory rows, read to resolve hits and mark them used.
        config: The resolved retrieval knobs (enabled, top_k, floor, budget).
    """

    embedder: Embedder
    index: VectorIndex
    store: MemoryStore
    config: MemoryRetrievalConfig

    def recall(
        self,
        query_text: str,
        *,
        project_id: ProjectId | None,
        now: float | None = None,
        config: MemoryRetrievalConfig | None = None,
    ) -> list[MemoryHit]:
        """Return the memories to inject for a turn, marking them used.

        Embeds ``query_text``, runs the scope-filtered KNN for the chat's project,
        drops hits below the similarity floor, applies the token budget in
        similarity order (skipping a row that would overflow rather than truncating
        it), then marks exactly the surviving rows as used.

        Arguments:
            query_text: The text the turn is about, usually the latest user message.
                A blank query short-circuits to no hits without embedding.
            project_id: The chat's owning project, or None for a no-project chat.
                Passed straight to the index so the scope boundary is the index's.
            now: Injection time in Unix seconds recorded on the used rows; defaults
                to the wall clock.
            config: The effective retrieval config for this turn, or None to use the
                retriever's base config. The request path passes the owning
                project's resolved config so a per-project control (memory.md
                section 5) takes effect without the retriever holding project state.

        Returns:
            The memories to inject, similarity-descending, already within the
            top_k, floor, and budget. Empty when memory is disabled, ``top_k`` is
            below 1, the query is blank, or nothing clears the floor.
        """
        cfg = config if config is not None else self.config
        # A per-project override may set top_k to 0 to disable recall for that
        # project (memory_policy accepts 0). Short-circuit before embedding so it
        # cleanly turns recall off with no wasted embed and no ValueError from the
        # index's positive-top_k guard.
        if not cfg.enabled or cfg.top_k < 1 or not query_text.strip():
            return []

        embedding = self.embedder.embed([query_text])[0]
        vector_hits = self.index.query(embedding, project_id=project_id, top_k=cfg.top_k)

        selected: list[MemoryHit] = []
        used_tokens = 0
        for hit in vector_hits:
            if hit.similarity < cfg.min_similarity:
                continue
            memory = self.store.get_memory(hit.memory_id)
            if memory is None:
                # The row was deleted between the index write and this read; skip
                # it rather than inject a dangling id.
                continue
            cost = estimate_tokens(memory.content)
            if used_tokens + cost > cfg.token_budget:
                # Skip the overflowing row whole (never truncate) and keep scanning:
                # a smaller, lower-similarity row may still fit (spec section 5).
                continue
            used_tokens += cost
            selected.append(MemoryHit(memory=memory, similarity=hit.similarity))

        if selected:
            stamp = now if now is not None else time.time()
            self.store.mark_used([hit.memory.id for hit in selected], stamp)
        return selected

    def recall_texts(
        self,
        query_text: str,
        *,
        project_id: ProjectId | None,
        now: float | None = None,
        config: MemoryRetrievalConfig | None = None,
    ) -> list[str]:
        """Recall memories and return just their content for the prompt block.

        A thin convenience over :meth:`recall` for the request path, which feeds
        the strings straight into ``TurnContext.memories`` and, through the prompt
        assembler, into the system message's memory section (spec section 6).

        Arguments:
            query_text: The text the turn is about.
            project_id: The chat's owning project, or None for a no-project chat.
            now: Injection time recorded on the used rows; defaults to the clock.
            config: The effective retrieval config for this turn, or None to use the
                retriever's base config.

        Returns:
            The injected memories' content, similarity-descending.
        """
        return [
            hit.memory.content
            for hit in self.recall(query_text, project_id=project_id, now=now, config=config)
        ]
