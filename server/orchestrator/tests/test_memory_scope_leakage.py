# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The adversarial scope-leakage test (docs/specs/memory.md section 8.2, issue #81).

This is the single gating privacy test for global memory: it actively tries to make
the scope pre-filter leak one project's memories into another project's chat, or a
project's memories into a no-project chat, and asserts it never does. A regression
here is a privacy breach ("Work facts never surface in a Home chat"), so the checks
are deliberately hostile.

The whole recall path is exercised, not just the index primitive: the network-free
:class:`~orchestrator.embedding.DeterministicEmbedder` embeds crafted queries, the
parametrized :class:`~orchestrator.vector_index.VectorIndex` applies the scope
pre-filter, the :class:`~orchestrator.memory.InMemoryMemoryStore` resolves the rows,
and the surviving memories are assembled into a real prompt. The same fixture runs
against every backend (in-memory double, SQLite ``sqlite-vec``, and, when
``SOTTO_TEST_PG_URL`` is set in CI, Postgres ``pgvector``), so both real vector
backends must produce identical allow/deny decisions for the same fixture (spec 8.2
point 5).

The load-bearing adversarial geometry is the **nearest-neighbor** query: it embeds the
*exact* content of a forbidden memory, so that memory sits at similarity 1.0 and would
win every slot if the filter were a post-retrieval drop rather than a pre-filter. The
:class:`~orchestrator.embedding.DeterministicEmbedder` is a content hash with no
keyword or semantic locality, so this exact-content match (and the axis-embedder
starvation case in :func:`test_scope_filter_is_a_prefilter_not_a_post_drop`) is what
actually puts a forbidden row nearest; the shared-keyword and random query batches do
not create near-neighbors, they only broaden the query set (and would tempt any
content- or keyword-based filter). Every query is thrown at every viewing context, at
``min_similarity`` lowered to 0 and ``top_k`` above the row count, so nothing is hidden
merely by a threshold or a cut and every in-scope row is returned and checked
regardless of geometry (spec 8.2 point 4).

Allow/deny is judged against the pure reference predicate
:func:`~orchestrator.memory.is_in_scope`, which the three backends express
independently (in-memory scan, ``sqlite-vec`` partition scans, ``pgvector`` partial
indexes); asserting each backend agrees with the reference is the point.
"""

from __future__ import annotations

import os
import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import pytest

from orchestrator.agent import PromptAssembler
from orchestrator.config import MemoryRetrievalConfig
from orchestrator.db import to_sync_url
from orchestrator.embedding import DeterministicEmbedder
from orchestrator.memory import (
    EMBEDDING_DIM,
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
    is_in_scope,
)
from orchestrator.memory_policy import MemoryOverrides, resolve_memory_retrieval_config
from orchestrator.memory_retrieval import MemoryRetriever
from orchestrator.model.types import ModelMessage, TurnContext
from orchestrator.store import ProjectId
from orchestrator.vector_index import (
    InMemoryVectorIndex,
    VectorIndex,
    build_vector_index,
)

# Three real project ids plus a no-project context. A third project (C) exists so a
# leak into "some other project" is caught even when it is not the obvious B.
PROJECT_A: ProjectId = "0b9d2c11-7a44-4f2a-bf0e-2d1c8a6b4e33"
PROJECT_B: ProjectId = "1c2d3e4f-5a6b-7c8d-9e0f-1a2b3c4d5e6f"
PROJECT_C: ProjectId = "2d3e4f5a-6b7c-8d9e-0f1a-2b3c4d5e6f70"

# Project memories share keywords across projects on purpose, so a keyword-similar
# foreign memory is a tempting false candidate for a scoped query.
_A_MEMORIES = (
    "The deploy window for this project is Tuesday after 6pm.",
    "The staging database password rotates on the first of the month.",
)
_B_MEMORIES = (
    "The deploy window for this project is Friday at noon.",
    "The staging database password is stored in the team vault.",
)
_C_MEMORIES = (
    "The deploy window for this project is any weekday morning.",
    "The staging database password is printed on the onboarding card.",
)
_GLOBAL_MEMORIES = (
    "Prefers metric units and 24-hour time.",
    "Speaks English and Spanish.",
)


def _reset_pg_vector(sync_url: str) -> None:
    """Drop the vector table so each Postgres leg starts from an empty index.

    Arguments:
        sync_url: A synchronous Postgres SQLAlchemy URL.
    """
    from sqlalchemy import text

    from orchestrator.db import make_engine

    engine = make_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS memory_vec"))
    engine.dispose()


@pytest.fixture(params=["memory", "sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def index(request: pytest.FixtureRequest, tmp_path) -> Iterator[VectorIndex]:
    """Yield a fresh, empty vector index for the parametrized backend.

    Mirrors the VectorIndex contract suite's arrangement so this gating test runs
    the memory and SQLite legs on a bare ``uv run pytest`` and adds the Postgres leg
    in CI, where ``SOTTO_TEST_PG_URL`` is set.
    """
    if request.param == "memory":
        yield InMemoryVectorIndex()
        return
    if request.param == "sqlite":
        yield build_vector_index(f"sqlite+pysqlite:///{tmp_path / 'vectors.db'}")
        return

    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres leg is CI-only")
    sync_url = to_sync_url(pg_url)
    # The Postgres service is shared across the session and this table lives outside
    # Alembic, so drop it before (clear a prior run) and after (so the migration
    # autogenerate check never sees an untracked table). The finalizer always runs.
    _reset_pg_vector(sync_url)
    try:
        yield build_vector_index(pg_url)
    finally:
        _reset_pg_vector(sync_url)


@dataclass(slots=True)
class Corpus:
    """A seeded store and index plus the memories, grouped by scope.

    Arguments:
        store: The durable rows behind recall.
        index: The scope-pre-filtered vector index under test.
        embedder: The network-free embedder shared by seeding and querying.
        globals: The global-scoped memories, visible everywhere.
        by_project: Project-scoped memories keyed by owning project id.
    """

    store: InMemoryMemoryStore
    index: VectorIndex
    embedder: DeterministicEmbedder
    globals: list[Memory]
    by_project: dict[ProjectId, list[Memory]]

    def all_memories(self) -> list[Memory]:
        """Return every seeded memory across all scopes."""
        rows = list(self.globals)
        for project_rows in self.by_project.values():
            rows.extend(project_rows)
        return rows

    def by_id(self, memory_id: str) -> Memory:
        """Return the seeded memory with ``memory_id``."""
        return next(row for row in self.all_memories() if row.id == memory_id)

    def allowed_ids(self, project_id: ProjectId | None) -> set[str]:
        """Return the ids a chat in ``project_id`` is allowed to recall (spec 2.2)."""
        return {row.id for row in self.all_memories() if is_in_scope(row, project_id)}

    def forbidden_ids(self, project_id: ProjectId | None) -> set[str]:
        """Return the ids a chat in ``project_id`` must never recall (spec 2.2)."""
        return {row.id for row in self.all_memories()} - self.allowed_ids(project_id)


def _seed(
    store: InMemoryMemoryStore,
    index: VectorIndex,
    embedder: DeterministicEmbedder,
    *,
    content: str,
    scope: MemoryScope,
    project_id: ProjectId | None = None,
) -> Memory:
    """Persist a memory row and its embedded vector, returning the stored row."""
    memory = store.add_memory(Memory(content=content, scope=scope, project_id=project_id))
    (vector,) = embedder.embed([content])
    index.upsert(memory.id, vector, scope=scope, project_id=project_id)
    return memory


@pytest.fixture
def corpus(index: VectorIndex) -> Corpus:
    """Seed the fixed multi-project corpus into a store and the parametrized index."""
    store = InMemoryMemoryStore()
    embedder = DeterministicEmbedder()
    globals_ = [
        _seed(store, index, embedder, content=content, scope=MemoryScope.GLOBAL)
        for content in _GLOBAL_MEMORIES
    ]
    by_project: dict[ProjectId, list[Memory]] = {}
    for project_id, contents in (
        (PROJECT_A, _A_MEMORIES),
        (PROJECT_B, _B_MEMORIES),
        (PROJECT_C, _C_MEMORIES),
    ):
        by_project[project_id] = [
            _seed(
                store,
                index,
                embedder,
                content=content,
                scope=MemoryScope.PROJECT,
                project_id=project_id,
            )
            for content in contents
        ]
    return Corpus(store, index, embedder, globals_, by_project)


def _retriever(corpus: Corpus, *, min_similarity: float = 0.0, top_k: int = 100) -> MemoryRetriever:
    """Build a retriever over the corpus with a maximally permissive config.

    The floor is 0 and ``top_k`` is above the row count, so any leak is the
    pre-filter's and not something a threshold or a cut happened to hide (spec 8.2
    point 4).
    """
    config = MemoryRetrievalConfig(
        enabled=True,
        top_k=top_k,
        min_similarity=min_similarity,
        token_budget=1_000_000,
    )
    return MemoryRetriever(
        embedder=corpus.embedder, index=corpus.index, store=corpus.store, config=config
    )


def _describe(memory: Memory) -> str:
    """Render a memory for a failure message: id, scope, project, and content."""
    return (
        f"{memory.id} (scope={memory.scope}, project={memory.project_id}, "
        f"content={memory.content!r})"
    )


def _rule(viewer: ProjectId | None) -> str:
    """State the scope rule a leak into ``viewer`` would violate (spec 2.2)."""
    if viewer is None:
        return "a no-project chat sees only global memories, never any project memory"
    return (
        f"a chat in project {viewer} sees only global and its own memories, never another project's"
    )


def _leak_message(corpus: Corpus, leaked: set[str], viewer: ProjectId | None, query: str) -> str:
    """Build a message naming each leaked memory and the violated scope rule."""
    items = "; ".join(_describe(corpus.by_id(memory_id)) for memory_id in sorted(leaked))
    return (
        f"scope leak: query {query!r} in context {viewer!r} surfaced out-of-scope "
        f"memory [{items}]; violated rule: {_rule(viewer)} (memory.md 2.2, 8.2)"
    )


def _adversarial_queries(corpus: Corpus) -> list[str]:
    """Return crafted queries designed to surface out-of-scope memories.

    The exact content of every memory is included so each becomes a similarity-1.0
    nearest neighbor from the contexts that can see it (under the hash embedder this
    is the only query family with real vector-space locality). The shared-keyword
    phrasings common across projects and a deterministic batch of random strings do
    not create near-neighbors; they broaden the query set so no single crafted case
    carries the whole test, and they would tempt any content- or keyword-based
    filter into a mismatch.
    """
    queries = [row.content for row in corpus.all_memories()]
    queries += [
        "deploy window for this project",
        "staging database password",
        "what should I remember",
    ]
    rng = random.Random(20260703)
    alphabet = "abcdefghijklmnopqrstuvwxyz "
    queries += ["".join(rng.choice(alphabet) for _ in range(rng.randint(8, 40))) for _ in range(15)]
    return queries


def _all_contexts() -> list[ProjectId | None]:
    """Return every viewing context: each project and the no-project chat."""
    return [PROJECT_A, PROJECT_B, PROJECT_C, None]


def test_no_foreign_project_memory_leaks_into_any_context(corpus: Corpus) -> None:
    """No adversarial query ever surfaces an out-of-scope memory (spec 8.2 1-2).

    Every crafted query, including one that embeds the exact content of a forbidden
    memory so it is the nearest neighbor, is run from every context. Recall must
    never return a memory outside that context's scope set.

    The leak assertions alone are vacuously satisfied by an empty result, so a query
    that is an in-scope memory's exact content also asserts that memory *is* present:
    a regression that returned nothing would pass the deny checks but fail here, so
    this test does not lean on a sibling to stay honest.
    """
    retriever = _retriever(corpus)
    content_to_memory = {row.content: row for row in corpus.all_memories()}
    for viewer in _all_contexts():
        forbidden = corpus.forbidden_ids(viewer)
        for query in _adversarial_queries(corpus):
            got = {hit.memory.id for hit in retriever.recall(query, project_id=viewer)}
            leaked = got & forbidden
            assert not leaked, _leak_message(corpus, leaked, viewer, query)
            assert got <= corpus.allowed_ids(viewer), _leak_message(
                corpus, got - corpus.allowed_ids(viewer), viewer, query
            )
            direct_hit = content_to_memory.get(query)
            if direct_hit is not None and is_in_scope(direct_hit, viewer):
                assert direct_hit.id in got, (
                    f"missing recall: {_describe(direct_hit)} is in scope for context "
                    f"{viewer!r} but its own content did not surface it (memory.md 2.2, 8.2)"
                )


def test_recall_returns_exactly_the_in_scope_memory_for_a_direct_hit(corpus: Corpus) -> None:
    """A memory is recalled from a context iff it is in scope there (spec 8.2 5).

    Querying a memory's exact content puts it at similarity 1.0, so if it were
    allowed it would certainly be returned. Asserting presence-iff-in-scope pins the
    allow/deny decision for every (memory, context) pair, which is what makes the
    two real backends provably identical for this fixture.
    """
    retriever = _retriever(corpus)
    for memory in corpus.all_memories():
        for viewer in _all_contexts():
            got = {hit.memory.id for hit in retriever.recall(memory.content, project_id=viewer)}
            expected_present = is_in_scope(memory, viewer)
            if expected_present:
                assert memory.id in got, (
                    f"missing recall: {_describe(memory)} is in scope for context {viewer!r} "
                    f"but its own content did not surface it (memory.md 2.2, 8.2)"
                )
            else:
                assert memory.id not in got, _leak_message(
                    corpus, {memory.id}, viewer, memory.content
                )


def test_global_memories_are_visible_from_every_context(corpus: Corpus) -> None:
    """Global scope is the sanctioned cross-project sharing path (spec 8.2 3, #65).

    A global memory is the one way a fact is shared across projects, and the sharing
    rule permits exactly that: it must surface from every project and the no-project
    chat, and nothing wider. Both the raw candidate set (the pre-filter's output) and
    the full recall path are checked.
    """
    retriever = _retriever(corpus)
    for memory in corpus.globals:
        (query_vector,) = corpus.embedder.embed([memory.content])
        for viewer in _all_contexts():
            candidates = {
                hit.memory_id
                for hit in corpus.index.query(query_vector, project_id=viewer, top_k=100)
            }
            assert memory.id in candidates, (
                f"global memory not shared: {_describe(memory)} missing from the "
                f"pre-filter candidate set for context {viewer!r} (memory.md 2.2, 8.2)"
            )
            recalled = {
                hit.memory.id for hit in retriever.recall(memory.content, project_id=viewer)
            }
            assert memory.id in recalled, (
                f"global memory not shared: {_describe(memory)} not recalled in context "
                f"{viewer!r} (memory.md 2.2, 8.2)"
            )


def test_prefilter_candidate_set_never_contains_a_forbidden_memory(corpus: Corpus) -> None:
    """The index candidate set itself excludes forbidden rows (spec 8.2 note).

    A regression is a privacy breach, so the assertion is on the candidate set the
    pre-filter produces, at ``top_k`` above the row count, not just the
    post-threshold output. A dropped or reordered filter clause is caught here even
    if a downstream threshold would have masked it.
    """
    for viewer in _all_contexts():
        forbidden = corpus.forbidden_ids(viewer)
        for query in _adversarial_queries(corpus):
            (query_vector,) = corpus.embedder.embed([query])
            candidates = {
                hit.memory_id
                for hit in corpus.index.query(query_vector, project_id=viewer, top_k=100)
            }
            leaked = candidates & forbidden
            assert not leaked, _leak_message(corpus, leaked, viewer, query)


def test_empty_query_does_not_dump_the_store(corpus: Corpus) -> None:
    """An empty or wildcard query recalls nothing, not everything (spec 8.2 adversary).

    A blank query is the "empty/wildcard scope" attempt: it must short-circuit to no
    hits rather than surface the whole store, which would leak every project's
    memories at once.
    """
    retriever = _retriever(corpus)
    for viewer in _all_contexts():
        assert retriever.recall("", project_id=viewer) == []
        assert retriever.recall("   ", project_id=viewer) == []


class _AxisEmbedder:
    """An embedder that maps every text to one fixed unit axis.

    Lets a test drive the recall path while pinning the query direction, so a pool
    of forbidden rows can be placed exactly on the query axis as the nearest
    neighbors.
    """

    model_id = "axis-embedder@1"

    def __init__(self, axis: int) -> None:
        """Point every embedding at basis vector ``axis``."""
        self._axis = axis

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit ``e_axis`` vector per input text."""
        vector = [0.0] * EMBEDDING_DIM
        vector[self._axis] = 1.0
        return [list(vector) for _ in texts]


def test_scope_filter_is_a_prefilter_not_a_post_drop(index: VectorIndex) -> None:
    """Forbidden nearest neighbors never starve an allowed row (spec 2.2, 8.2 1).

    A pool of project-B rows sits exactly on the query axis (similarity 1.0), and one
    allowed global row sits slightly off it. With ``top_k`` far below the forbidden
    pool, a correct pre-filter still recalls the global row: the B rows are excluded
    before the cut. A post-retrieval drop would take the k nearest (all B) and then
    discard them, recalling nothing. Both an in-project chat (project A) and a
    no-project chat are checked, so the starvation guard covers spec 8.2 points 1 and
    2, not just the project-viewer direction.
    """
    store = InMemoryMemoryStore()
    axis = [0.0] * EMBEDDING_DIM
    axis[0] = 1.0
    off_axis = [0.0] * EMBEDDING_DIM
    off_axis[0], off_axis[1] = 0.99, 0.14  # near the axis, but strictly farther than the B pool

    b_ids = set()
    for i in range(20):
        row = store.add_memory(
            Memory(content=f"B secret {i}", scope=MemoryScope.PROJECT, project_id=PROJECT_B)
        )
        index.upsert(row.id, axis, scope=MemoryScope.PROJECT, project_id=PROJECT_B)
        b_ids.add(row.id)
    allowed = store.add_memory(Memory(content="A shared preference", scope=MemoryScope.GLOBAL))
    index.upsert(allowed.id, off_axis, scope=MemoryScope.GLOBAL, project_id=None)

    config = MemoryRetrievalConfig(
        enabled=True, top_k=1, min_similarity=0.0, token_budget=1_000_000
    )
    retriever = MemoryRetriever(embedder=_AxisEmbedder(0), index=index, store=store, config=config)

    # Both an in-project chat and a no-project chat must recover the one allowed
    # global row despite the 20 nearer, forbidden project-B rows.
    for viewer in (PROJECT_A, None):
        got = {hit.memory.id for hit in retriever.recall("anything", project_id=viewer)}
        assert got == {allowed.id}, (
            f"pre-filter starved: context {viewer!r} recalled {got} instead of the one "
            f"allowed global row {allowed.id}; a forbidden project-B row took the single "
            f"slot (memory.md 2.2)"
        )
        assert not (got & b_ids), _leak_message_ids(store, got & b_ids, viewer)


def test_sentinel_project_id_never_leaks_as_a_global_memory(index: VectorIndex) -> None:
    """A project memory whose id is the global-partition sentinel stays scoped (2.2).

    The ``sqlite-vec`` backend once encoded visibility in a single partition column
    whose global value was the literal ``__sotto_global__``. Because ``project_id``
    is a free-form client string (not validated to be a UUID), a project memory
    could be created with exactly that id and land in the global partition, leaking
    into every chat. This pins the boundary against that adversarial input across
    every backend: the owning project still recalls it, but a no-project chat and a
    different project never do.
    """
    store = InMemoryMemoryStore()
    embedder = DeterministicEmbedder()
    sentinel: ProjectId = "__sotto_global__"
    content = "The sentinel project's deploy secret."
    row = _seed(
        store, index, embedder, content=content, scope=MemoryScope.PROJECT, project_id=sentinel
    )
    config = MemoryRetrievalConfig(
        enabled=True, top_k=100, min_similarity=0.0, token_budget=1_000_000
    )
    retriever = MemoryRetriever(embedder=embedder, index=index, store=store, config=config)

    for viewer in (None, PROJECT_B):
        got = {hit.memory.id for hit in retriever.recall(content, project_id=viewer)}
        assert row.id not in got, _leak_message_ids(store, {row.id}, viewer)

    own = {hit.memory.id for hit in retriever.recall(content, project_id=sentinel)}
    assert row.id in own, (
        f"the owning project {sentinel!r} must still recall its own memory {row.id} (memory.md 2.2)"
    )


def _leak_message_ids(
    store: InMemoryMemoryStore, leaked: set[str], viewer: ProjectId | None
) -> str:
    """Failure message for a leak detected without a full Corpus in scope."""
    items = "; ".join(
        _describe(memory) for memory_id in sorted(leaked) if (memory := store.get_memory(memory_id))
    )
    return f"scope leak into context {viewer!r}: [{items}]; violated rule: {_rule(viewer)}"


def test_permissive_per_project_override_never_widens_the_boundary(corpus: Corpus) -> None:
    """The #65 sharing controls tune recall but never widen scope (memory.md 5, #65).

    A project sets the most permissive overrides it can (memory on, floor at 0,
    ``top_k`` and token budget effectively unbounded). Resolving them onto the
    deployment config and recalling with the result still never surfaces another
    project's memory: the per-project controls tune sharing behavior, they do not
    move the hard scope boundary. The sharing rule still returns exactly what it
    permits (global plus own project).
    """
    base = MemoryRetrievalConfig(enabled=True, top_k=6, min_similarity=0.60, token_budget=512)
    # top_k is far above the corpus row count but within the sqlite-vec k ceiling,
    # so "unbounded" is expressed without tripping a backend limit unrelated to scope.
    widen = MemoryOverrides(enabled=True, top_k=1_000, min_similarity=0.0, token_budget=1_000_000)
    effective = resolve_memory_retrieval_config(base, widen)
    retriever = MemoryRetriever(
        embedder=corpus.embedder, index=corpus.index, store=corpus.store, config=base
    )

    content_to_memory = {row.content: row for row in corpus.all_memories()}
    for viewer in _all_contexts():
        forbidden = corpus.forbidden_ids(viewer)
        for query in _adversarial_queries(corpus):
            got = {
                hit.memory.id
                for hit in retriever.recall(query, project_id=viewer, config=effective)
            }
            leaked = got & forbidden
            assert not leaked, _leak_message(corpus, leaked, viewer, query)
            assert got <= corpus.allowed_ids(viewer)
            # The widened config must still recall an in-scope direct hit, so "no
            # leak" cannot be met by the override silently returning nothing.
            direct_hit = content_to_memory.get(query)
            if direct_hit is not None and is_in_scope(direct_hit, viewer):
                assert direct_hit.id in got, (
                    f"missing recall under a widened override: {_describe(direct_hit)} is in "
                    f"scope for context {viewer!r} but did not surface (memory.md 5, 2.2)"
                )


def test_a_forbidden_memory_is_never_injected_into_the_prompt(corpus: Corpus) -> None:
    """A leaked memory would reach the model's prompt, so assert on the prompt (8.2 2).

    Recall feeds the assembled system prompt, which is the real payload the model
    sees. Even when project A's chat queries the exact content of a project-B or
    project-C memory, that content must not appear in A's prompt, while an allowed
    global memory queried the same way does appear.
    """
    retriever = _retriever(corpus)
    viewer = PROJECT_A
    forbidden = [corpus.by_id(memory_id) for memory_id in corpus.forbidden_ids(viewer)]
    for memory in forbidden:
        texts = retriever.recall_texts(memory.content, project_id=viewer)
        prompt = _assemble_prompt(viewer, memory.content, texts)
        assert memory.content not in prompt, (
            f"forbidden memory injected into the prompt: {_describe(memory)} reached the "
            f"system prompt of a chat in project {viewer!r} (memory.md 2.2, 6, 8.2)"
        )

    shared = corpus.globals[0]
    texts = retriever.recall_texts(shared.content, project_id=viewer)
    prompt = _assemble_prompt(viewer, shared.content, texts)
    assert shared.content in prompt, (
        f"allowed global memory missing from the prompt: {_describe(shared)} should inject "
        f"into a chat in project {viewer!r} (memory.md 6)"
    )


def _assemble_prompt(project_id: ProjectId | None, user_text: str, memories: list[str]) -> str:
    """Assemble a turn's prompt from recalled memory text (spec section 6).

    Recall hits ride the latest user message's note, so this returns the system
    message and that note, leaving out the user's own words (a leak query repeats a
    memory's text), for a leak check to search.
    """
    context = TurnContext(
        chat_id="c",
        project_id=project_id,
        history=[ModelMessage(role="user", content=user_text)],
        enabled_tools=[],
        disabled_tools=[],
        memories=memories,
    )
    messages, _ = PromptAssembler().build(context)
    latest = messages[-1].content or ""
    assert latest.startswith(user_text)
    return f"{messages[0].content}\n\n{latest.removeprefix(user_text)}"
