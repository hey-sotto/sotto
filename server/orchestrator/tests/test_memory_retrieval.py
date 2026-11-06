# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Retrieval and prompt-injection tests for global memory (#64).

These cover ``docs/specs/memory.md`` sections 2, 5, and 6: recall is an embed then
scope-filtered KNN, the normalized-similarity floor and the token budget cut the
candidate set, only the injected rows are marked used, and the surviving memories
render into the assembled prompt. The embedder and index are network-free doubles
so the suite stays GPU-free.

The similarity a hit carries is engineered, not incidental: the query embeds to the
first basis vector and each memory's stored vector is chosen so the index reports an
exact target similarity (``_vec_for_similarity``), which lets the ordering,
threshold, and budget assertions be precise rather than approximate.
"""

from __future__ import annotations

import math

import httpx
import pytest

from orchestrator.agent import PromptAssembler
from orchestrator.config import MemoryRetrievalConfig, load_memory_retrieval_config
from orchestrator.memory import (
    EMBEDDING_DIM,
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
)
from orchestrator.memory_retrieval import MemoryRetriever, estimate_tokens
from orchestrator.model.types import ModelMessage, TurnContext
from orchestrator.vector_index import InMemoryVectorIndex

PROJECT_A = "0b9d2c11-7a44-4f2a-bf0e-2d1c8a6b4e33"
PROJECT_B = "1c2d3e4f-5a6b-7c8d-9e0f-1a2b3c4d5e6f"


def _vec_for_similarity(similarity: float) -> list[float]:
    """Return a unit vector the index scores at ``similarity`` against the query.

    The query embeds to ``e0`` (see :class:`_QueryEmbedder`). For unit vectors the
    in-memory index reports ``(1 + dot) / 2``, so a stored vector whose first
    component is ``2 * similarity - 1`` (padded to unit norm on a second axis)
    lands at exactly the requested similarity.
    """
    first = 2.0 * similarity - 1.0
    rest = math.sqrt(max(0.0, 1.0 - first * first))
    vector = [0.0] * EMBEDDING_DIM
    vector[0] = first
    vector[1] = rest
    return vector


class _QueryEmbedder:
    """A network-free embedder that maps every text to the first basis vector."""

    model_id = "test-embedder@1"

    def __init__(self) -> None:
        """Start with no recorded calls."""
        self.calls: list[list[str]] = []

    def embed(self, texts):
        """Record the batch and return one ``e0`` vector per input text."""
        self.calls.append(list(texts))
        e0 = [0.0] * EMBEDDING_DIM
        e0[0] = 1.0
        return [list(e0) for _ in texts]


class _ExplodingEmbedder:
    """An embedder that fails if used, proving a disabled recall never embeds."""

    model_id = "unused@1"

    def embed(self, texts):
        """Fail loudly: a disabled or empty-query recall must not embed."""
        raise AssertionError("embedder must not be called")


def _seed(
    store: InMemoryMemoryStore,
    index: InMemoryVectorIndex,
    *,
    content: str,
    similarity: float,
    scope: MemoryScope = MemoryScope.GLOBAL,
    project_id: str | None = None,
) -> Memory:
    """Persist a memory row and its scored vector, returning the stored row."""
    memory = store.add_memory(Memory(content=content, scope=scope, project_id=project_id))
    index.upsert(
        memory.id,
        _vec_for_similarity(similarity),
        scope=scope,
        project_id=project_id,
    )
    return memory


def _retriever(
    store: InMemoryMemoryStore,
    index: InMemoryVectorIndex,
    embedder: object,
    *,
    enabled: bool = True,
    top_k: int = 6,
    min_similarity: float = 0.0,
    token_budget: int = 10_000,
) -> MemoryRetriever:
    """Build a retriever over the doubles with an explicit retrieval config."""
    config = MemoryRetrievalConfig(
        enabled=enabled,
        top_k=top_k,
        min_similarity=min_similarity,
        token_budget=token_budget,
    )
    return MemoryRetriever(embedder=embedder, index=index, store=store, config=config)


def test_estimate_tokens_rounds_up() -> None:
    """The fallback estimate is 4 chars per token, rounded up (spec section 5)."""
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_disabled_recall_returns_empty_without_embedding() -> None:
    """A disabled master switch is a no-op that never dials the embedder."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="Prefers metric units.", similarity=0.99)
    retriever = _retriever(store, index, _ExplodingEmbedder(), enabled=False)

    assert retriever.recall("anything", project_id=None) == []


def test_empty_query_returns_empty_without_embedding() -> None:
    """A blank query has nothing to match, so recall short-circuits before embed."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="Prefers metric units.", similarity=0.99)
    retriever = _retriever(store, index, _ExplodingEmbedder())

    assert retriever.recall("   ", project_id=None) == []


def test_recall_orders_by_similarity_and_honors_top_k() -> None:
    """Hits come back similarity-descending and cut to top_k (spec section 6)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="high", similarity=0.90)
    _seed(store, index, content="mid", similarity=0.80)
    _seed(store, index, content="low", similarity=0.70)
    retriever = _retriever(store, index, _QueryEmbedder(), top_k=2)

    hits = retriever.recall("q", project_id=None)

    assert [hit.memory.content for hit in hits] == ["high", "mid"]
    assert hits[0].similarity > hits[1].similarity


def test_min_similarity_floor_drops_weak_hits() -> None:
    """Candidates below the normalized floor are dropped (spec section 5)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="strong", similarity=0.90)
    _seed(store, index, content="weak", similarity=0.55)
    retriever = _retriever(store, index, _QueryEmbedder(), min_similarity=0.60)

    hits = retriever.recall("q", project_id=None)

    assert [hit.memory.content for hit in hits] == ["strong"]


def test_min_similarity_floor_is_inclusive() -> None:
    """A hit exactly at the floor is kept: the boundary is >=, not > (section 5)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    # 0.5 is exact under the index's (1 + dot) / 2 with an orthogonal stored vector,
    # so the equality path is tested without floating-point slack.
    at_floor = _seed(store, index, content="at floor", similarity=0.50)
    _seed(store, index, content="below floor", similarity=0.40)
    retriever = _retriever(store, index, _QueryEmbedder(), min_similarity=0.50)

    hits = retriever.recall("q", project_id=None)

    assert [hit.memory.id for hit in hits] == [at_floor.id]


def test_token_budget_boundary_is_inclusive() -> None:
    """A row costing exactly the remaining budget is kept, not skipped (section 5)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    exact = _seed(store, index, content="y" * 40, similarity=0.90)  # exactly 10 tokens
    retriever = _retriever(store, index, _QueryEmbedder(), token_budget=10)

    hits = retriever.recall("q", project_id=None)

    assert [hit.memory.id for hit in hits] == [exact.id]


def test_token_budget_skips_overflow_and_keeps_smaller_later_rows() -> None:
    """An overflowing row is skipped, not truncated, and lower rows still fit."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    big = _seed(store, index, content="x" * 240, similarity=0.90)  # ~60 tokens
    small = _seed(store, index, content="y" * 40, similarity=0.80)  # ~10 tokens
    retriever = _retriever(store, index, _QueryEmbedder(), token_budget=50)

    hits = retriever.recall("q", project_id=None)

    # The nearest row overflows the budget and is skipped whole; the smaller,
    # lower-similarity row still lands. Nothing is truncated.
    assert [hit.memory.id for hit in hits] == [small.id]
    assert big.content not in {hit.memory.content for hit in hits}


def test_mark_used_credits_only_injected_rows() -> None:
    """Only rows that survived the budget cut are marked used (spec section 6)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    kept = _seed(store, index, content="y" * 40, similarity=0.80)
    dropped = _seed(store, index, content="x" * 240, similarity=0.90)
    retriever = _retriever(store, index, _QueryEmbedder(), token_budget=50)

    retriever.recall("q", project_id=None, now=1000.0)

    assert store.get_memory(kept.id).use_count == 1
    assert store.get_memory(kept.id).last_used_at == 1000.0
    assert store.get_memory(dropped.id).use_count == 0
    assert store.get_memory(dropped.id).last_used_at is None


def test_recall_skips_hits_with_no_store_row() -> None:
    """A vector whose memory row is gone is skipped, not crashed on."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    present = _seed(store, index, content="present", similarity=0.90)
    orphan = _seed(store, index, content="orphan", similarity=0.95)
    store.delete_memory(orphan.id)  # vector lingers until its own delete

    hits = _retriever(store, index, _QueryEmbedder()).recall("q", project_id=None)

    assert [hit.memory.id for hit in hits] == [present.id]


def test_scope_filter_hides_other_projects_and_no_project_sees_only_global() -> None:
    """The scope pre-filter never yields a foreign project's memory (spec 2.2)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    a_mem = _seed(
        store,
        index,
        content="A fact",
        similarity=0.95,
        scope=MemoryScope.PROJECT,
        project_id=PROJECT_A,
    )
    b_mem = _seed(
        store,
        index,
        content="B fact",
        similarity=0.99,  # nearest, but forbidden
        scope=MemoryScope.PROJECT,
        project_id=PROJECT_B,
    )
    g_mem = _seed(store, index, content="Global fact", similarity=0.60)
    retriever = _retriever(store, index, _QueryEmbedder(), top_k=10)

    in_a = {hit.memory.id for hit in retriever.recall("q", project_id=PROJECT_A)}
    assert in_a == {a_mem.id, g_mem.id}
    assert b_mem.id not in in_a

    no_project = {hit.memory.id for hit in retriever.recall("q", project_id=None)}
    assert no_project == {g_mem.id}


def test_recall_texts_feed_the_assembled_prompt() -> None:
    """Recalled memory text rides the latest user message's note (spec section 6)."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="Prefers 24-hour time.", similarity=0.90)
    retriever = _retriever(store, index, _QueryEmbedder())

    texts = retriever.recall_texts("what time is the meeting", project_id=None)
    ctx = TurnContext(
        chat_id="c",
        project_id=None,
        history=[ModelMessage(role="user", content="what time is the meeting")],
        enabled_tools=[],
        disabled_tools=[],
        memories=texts,
    )
    messages, _ = PromptAssembler().build(ctx)

    assert "Prefers 24-hour time." not in messages[0].content
    assert messages[-1].content.endswith("Related memories:\n- Prefers 24-hour time.]")


def test_load_memory_retrieval_config_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset environment yields the spec-baseline retrieval defaults (section 5)."""
    for key in (
        "SOTTO_MEMORY_ENABLED",
        "SOTTO_MEMORY_TOP_K",
        "SOTTO_MEMORY_MIN_SIMILARITY",
        "SOTTO_MEMORY_TOKEN_BUDGET",
    ):
        monkeypatch.delenv(key, raising=False)

    config = load_memory_retrieval_config()

    assert config.enabled is False
    assert config.top_k == 6
    assert config.min_similarity == pytest.approx(0.60)
    assert config.token_budget == 512


def test_load_memory_retrieval_config_reads_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each retrieval knob is overridable from the environment (section 5)."""
    monkeypatch.setenv("SOTTO_MEMORY_ENABLED", "true")
    monkeypatch.setenv("SOTTO_MEMORY_TOP_K", "3")
    monkeypatch.setenv("SOTTO_MEMORY_MIN_SIMILARITY", "0.42")
    monkeypatch.setenv("SOTTO_MEMORY_TOKEN_BUDGET", "128")

    config = load_memory_retrieval_config()

    assert config.enabled is True
    assert config.top_k == 3
    assert config.min_similarity == pytest.approx(0.42)
    assert config.token_budget == 128


def test_recall_honors_a_per_call_config_override() -> None:
    """A config passed to recall wins over the retriever's base config (#65).

    This is the seam the per-project controls drive: the request path resolves the
    owning project's overrides into an effective config and hands it to recall, so
    one project can tighten top_k without touching the deployment default.
    """
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="high", similarity=0.90)
    _seed(store, index, content="mid", similarity=0.80)
    _seed(store, index, content="low", similarity=0.70)
    retriever = _retriever(store, index, _QueryEmbedder(), top_k=6)

    tightened = MemoryRetrievalConfig(
        enabled=True, top_k=1, min_similarity=0.0, token_budget=10_000
    )
    hits = retriever.recall("q", project_id=None, config=tightened)

    assert [hit.memory.content for hit in hits] == ["high"]


def test_recall_config_override_can_disable_a_project() -> None:
    """A disabled effective config suppresses recall even on an enabled retriever."""
    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="Prefers metric units.", similarity=0.99)
    retriever = _retriever(store, index, _ExplodingEmbedder(), enabled=True)

    off = MemoryRetrievalConfig(enabled=False)
    assert retriever.recall("anything", project_id=None, config=off) == []


async def test_chat_completion_injects_recalled_memory_into_the_model_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A completion turn injects recalled memory into the model's prompt.

    Exercises the request-path wiring end to end: with the process retriever seeded
    and enabled, the memory text reaches the latest user message's note in the
    request the backend receives, and stays out of the system message (memory.md
    section 6). The backend is the scripted double, so the turn
    stays GPU-free and records the request it was handed.
    """
    from orchestrator.main import app, get_model_client
    from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
    from orchestrator.sql_store import build_store

    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="Prefers 24-hour time.", similarity=0.90)
    retriever = _retriever(store, index, _QueryEmbedder())

    monkeypatch.setattr("orchestrator.main.store", build_store("memory"))
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    monkeypatch.setattr("orchestrator.main._memory_retriever", retriever)

    backend = ScriptedModelClient([ScriptedStep(text="Sure.")])
    app.dependency_overrides[get_model_client] = lambda: backend
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            response = await ac.post(
                "/v1/chat/completions",
                json={
                    "model": "sotto",
                    "messages": [{"role": "user", "content": "when is the meeting"}],
                },
            )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    sent = backend.calls[0].messages
    assert "Prefers 24-hour time." not in sent[0].content
    assert sent[-1].content.endswith("Related memories:\n- Prefers 24-hour time.]")


async def test_project_memory_override_suppresses_recall_in_the_request_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project whose override disables memory gets no injection (#65).

    The process retriever is seeded and globally enabled, but the routed project
    carries ``memory_overrides = {enabled: False}``. The request path must resolve
    that override and suppress recall for this project, proving the per-project
    control actually reaches the prompt (memory.md section 5).
    """
    from orchestrator.main import app, get_model_client
    from orchestrator.memory_policy import MemoryOverrides
    from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
    from orchestrator.sql_store import build_store

    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    _seed(store, index, content="Prefers 24-hour time.", similarity=0.90)
    retriever = _retriever(store, index, _QueryEmbedder())

    app_store = build_store("memory")
    muted = app_store.create_project("Muted", memory_overrides=MemoryOverrides(enabled=False))
    monkeypatch.setattr("orchestrator.main.store", app_store)
    monkeypatch.setattr("orchestrator.main._memory_retriever", retriever)

    backend = ScriptedModelClient([ScriptedStep(text="Sure.")])
    app.dependency_overrides[get_model_client] = lambda: backend
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            response = await ac.post(
                "/v1/chat/completions",
                headers={"X-Sotto-Project-Id": muted.id},
                json={
                    "model": "sotto",
                    "messages": [{"role": "user", "content": "when is the meeting"}],
                },
            )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert response.status_code == 200
    sent = backend.calls[0].messages
    assert all("Prefers 24-hour time." not in (message.content or "") for message in sent)
    assert "Related memories:" not in (sent[-1].content or "")


async def test_a_forgotten_memory_leaves_the_earlier_messages_of_an_open_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A memory the owner deletes stops riding the note an earlier message was sent with.

    The memo keeps each earlier message's note, recall hits included, so without the
    clear a forgotten memory would ride every later turn of an open chat until the
    process restarts. ``DELETE /v1/memories/{id}`` clears the memo (memory.md 6).
    """
    from orchestrator.chat_titles import is_title_request
    from orchestrator.main import app, get_model_client
    from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
    from orchestrator.sql_store import build_store

    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    forgotten = _seed(store, index, content="Prefers 24-hour time.", similarity=0.90)
    retriever = _retriever(store, index, _QueryEmbedder())
    monkeypatch.setattr("orchestrator.main.store", build_store("memory"))
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    monkeypatch.setattr("orchestrator.main.memory_store", store)
    monkeypatch.setattr("orchestrator.main._memory_retriever", retriever)

    backend = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text="Sure."))
    app.dependency_overrides[get_model_client] = lambda: backend
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            first = await ac.post(
                "/v1/chat/completions",
                json={"model": "sotto", "messages": [{"role": "user", "content": "when?"}]},
            )
            deleted = await ac.delete(f"/v1/memories/{forgotten.id}")
            await ac.post(
                "/v1/chat/completions",
                headers={"X-Sotto-Chat-Id": first.headers["x-sotto-chat-id"]},
                json={
                    "model": "sotto",
                    "messages": [
                        {"role": "user", "content": "when?"},
                        {"role": "assistant", "content": "Sure."},
                        {"role": "user", "content": "and later?"},
                    ],
                },
            )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    assert deleted.status_code == 204
    turns = [call.messages for call in backend.calls if not is_title_request(call)]
    assert len(turns) == 2
    assert "Prefers 24-hour time." in (turns[0][-1].content or "")
    assert "Prefers 24-hour time." not in (turns[1][1].content or "")


async def test_a_memory_forgotten_during_recall_does_not_ride_the_open_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete that lands between a turn's recall and its assembly is not memoized.

    The turn recalled the memory before the delete cleared the memo, so its own note
    carries it; but that note must not be remembered, or the forgotten memory would
    ride the message on every later turn of the chat.
    """
    from orchestrator.agent import forget_turn_notes
    from orchestrator.chat_titles import is_title_request
    from orchestrator.main import app, get_model_client
    from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
    from orchestrator.sql_store import build_store

    store, index = InMemoryMemoryStore(), InMemoryVectorIndex()
    forgotten = _seed(store, index, content="Prefers 24-hour time.", similarity=0.90)
    real = _retriever(store, index, _QueryEmbedder())

    class _RacingRetriever:
        """Recalls, then has the owner's delete land before the turn assembles."""

        config = real.config
        raced = False

        def recall_texts(self, *args: object, **kwargs: object) -> list[str]:
            hits = real.recall_texts(*args, **kwargs)  # type: ignore[arg-type]
            if not self.raced:
                self.raced = True
                store.delete_memory(forgotten.id)
                forget_turn_notes()
            return hits

    retriever = _RacingRetriever()
    monkeypatch.setattr("orchestrator.main.store", build_store("memory"))
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    monkeypatch.setattr("orchestrator.main.memory_store", store)
    monkeypatch.setattr("orchestrator.main._memory_retriever", retriever)

    backend = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text="Sure."))
    app.dependency_overrides[get_model_client] = lambda: backend
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            first = await ac.post(
                "/v1/chat/completions",
                json={"model": "sotto", "messages": [{"role": "user", "content": "when?"}]},
            )
            await ac.post(
                "/v1/chat/completions",
                headers={"X-Sotto-Chat-Id": first.headers["x-sotto-chat-id"]},
                json={
                    "model": "sotto",
                    "messages": [
                        {"role": "user", "content": "when?"},
                        {"role": "assistant", "content": "Sure."},
                        {"role": "user", "content": "and later?"},
                    ],
                },
            )
    finally:
        app.dependency_overrides.pop(get_model_client, None)

    turns = [call.messages for call in backend.calls if not is_title_request(call)]
    assert len(turns) == 2
    assert "Prefers 24-hour time." in (turns[0][-1].content or "")
    assert "Prefers 24-hour time." not in (turns[1][1].content or "")
