# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The shared VectorIndex contract suite (docs/specs/memory.md section 2).

One parametrized module encodes upsert and scope-pre-filtered top-k retrieval
once and runs it against every backend: the in-memory double, the SQLite
``sqlite-vec`` index, and, when ``SOTTO_TEST_PG_URL`` is set, the Postgres
``pgvector`` index. The Postgres parameter is marked so a local ``uv run pytest``
runs only memory and sqlite; CI provides an ephemeral pgvector-enabled Postgres
and sets the variable, matching the ChatStore contract's arrangement.

Geometry is controlled by upserting explicit unit vectors so similarity ordering
is deterministic across backends, and one end-to-end case drives the
:class:`~orchestrator.embedding.DeterministicEmbedder` through the index to prove
the embed-then-index path. The scope cases here are the foundation the
adversarial scope-leakage test (issue #81) hardens.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from orchestrator.db import to_sync_url
from orchestrator.embedding import DeterministicEmbedder
from orchestrator.memory import EMBEDDING_DIM, MemoryScope
from orchestrator.vector_index import (
    InMemoryVectorIndex,
    VectorIndex,
    build_vector_index,
)


def _unit(axes: dict[int, float]) -> list[float]:
    """Return an L2-normalized vector with the given nonzero axis weights.

    Arguments:
        axes: Map of component index to raw weight; all others are zero.

    Returns:
        A unit vector of the locked dimension.
    """
    vector = [0.0] * EMBEDDING_DIM
    for index, weight in axes.items():
        vector[index] = weight
    norm = math.sqrt(sum(component * component for component in vector))
    return [component / norm for component in vector]


@dataclass(slots=True)
class _Factory:
    """A reusable way to open a fresh index of one backend.

    Arguments:
        open: Callable returning a VectorIndex pointed at the same target.
    """

    open: Callable[[], VectorIndex]


def _require_pg_url() -> str:
    """Return ``SOTTO_TEST_PG_URL`` or skip when it is unset."""
    pg_url = os.environ.get("SOTTO_TEST_PG_URL")
    if not pg_url:
        pytest.skip("SOTTO_TEST_PG_URL not set; Postgres contract leg is CI-only")
    return pg_url


def _reset_pg_vector(sync_url: str) -> None:
    """Drop the vector table so each Postgres test starts from an empty index.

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
def factory(request: pytest.FixtureRequest, tmp_path) -> Iterator[_Factory]:
    """Yield a backend factory for the parametrized index under test."""
    if request.param == "memory":
        index = InMemoryVectorIndex()
        yield _Factory(open=lambda: index)
        return

    if request.param == "sqlite":
        db_url = f"sqlite+pysqlite:///{tmp_path / 'vectors.db'}"
        yield _Factory(open=lambda: build_vector_index(db_url))
        return

    pg_url = _require_pg_url()
    sync_url = to_sync_url(pg_url)
    # The Postgres service is shared across the whole pytest session, and this
    # table lives outside Alembic, so drop it both before (clear a prior run) and
    # after (so the migration autogenerate "no diff" check never sees an untracked
    # table). The finalizer runs even if a test fails.
    _reset_pg_vector(sync_url)
    try:
        yield _Factory(open=lambda: build_vector_index(pg_url))
    finally:
        _reset_pg_vector(sync_url)


@pytest.fixture
def index(factory: _Factory) -> VectorIndex:
    """Open a fresh index from the parametrized factory."""
    return factory.open()


def test_upsert_then_query_returns_exact_match(index: VectorIndex) -> None:
    """Querying with a stored vector returns it at similarity 1.0."""
    vector = _unit({0: 1.0})
    index.upsert("m1", vector, scope=MemoryScope.GLOBAL, project_id=None)
    hits = index.query(vector, project_id=None, top_k=5)
    assert [hit.memory_id for hit in hits] == ["m1"]
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-6)


def test_top_k_orders_by_similarity_descending(index: VectorIndex) -> None:
    """Hits come back nearest-first and the cut keeps only the top-k."""
    index.upsert("near", _unit({0: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    index.upsert("mid", _unit({0: 1.0, 1: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    index.upsert("far", _unit({1: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)

    ordered = index.query(_unit({0: 1.0}), project_id=None, top_k=3)
    assert [hit.memory_id for hit in ordered] == ["near", "mid", "far"]
    assert ordered[0].similarity == pytest.approx(1.0, abs=1e-6)
    assert ordered[1].similarity == pytest.approx((1 + 1 / math.sqrt(2)) / 2, abs=1e-6)
    assert ordered[2].similarity == pytest.approx(0.5, abs=1e-6)

    top1 = index.query(_unit({0: 1.0}), project_id=None, top_k=1)
    assert [hit.memory_id for hit in top1] == ["near"]


def test_similarity_is_normalized_to_unit_interval(index: VectorIndex) -> None:
    """The opposite vector maps to similarity 0, so results stay in [0, 1]."""
    index.upsert("m", _unit({0: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    (hit,) = index.query(_unit({0: -1.0}), project_id=None, top_k=5)
    assert hit.similarity == pytest.approx(0.0, abs=1e-6)


def test_upsert_replaces_in_place(index: VectorIndex) -> None:
    """Re-upserting an id updates its vector without creating a duplicate."""
    index.upsert("m", _unit({0: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    index.upsert("m", _unit({1: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)

    hits = index.query(_unit({1: 1.0}), project_id=None, top_k=5)
    assert [hit.memory_id for hit in hits] == ["m"]
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-6)


def test_delete_removes_the_vector(index: VectorIndex) -> None:
    """A deleted vector never appears again; deleting an unknown id is a no-op."""
    index.upsert("m", _unit({0: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    index.delete("m")
    index.delete("ghost")  # no-op, must not raise
    assert index.query(_unit({0: 1.0}), project_id=None, top_k=5) == []


def test_scope_prefilter_keeps_projects_isolated(index: VectorIndex) -> None:
    """A chat sees global plus its own project, never another project (spec 2.2).

    Even when a forbidden project's vector is the nearest neighbor in raw vector
    space, it is excluded before the top-k cut, so it never takes a slot.
    """
    shared_axis = _unit({0: 1.0})
    index.upsert("global", _unit({2: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    index.upsert("a", shared_axis, scope=MemoryScope.PROJECT, project_id="A")
    index.upsert("b", shared_axis, scope=MemoryScope.PROJECT, project_id="B")

    # Project A queries along the axis both project rows sit on. Only A's row and
    # the global row are candidates; B's identical-direction row is filtered out.
    in_a = index.query(shared_axis, project_id="A", top_k=10)
    assert {hit.memory_id for hit in in_a} == {"a", "global"}

    in_b = index.query(shared_axis, project_id="B", top_k=10)
    assert {hit.memory_id for hit in in_b} == {"b", "global"}


def test_scope_prefilter_is_applied_before_top_k(index: VectorIndex) -> None:
    """The scope boundary is a pre-filter, so allowed rows are never starved.

    A forbidden project fills every one of the globally-nearest slots, and one
    allowed global row sits slightly farther. With ``top_k`` far below the
    forbidden pool, a correct pre-filter still returns the allowed row: the
    forbidden rows are excluded before the cut, not after. A post-filter would
    take the k nearest (all forbidden) and then drop them, returning nothing.
    This is the load-bearing property of spec section 2.2 and the case a
    ``top_k >= row count`` test cannot distinguish; both backends must agree.
    """
    axis = _unit({0: 1.0})
    for i in range(20):
        index.upsert(f"b{i}", axis, scope=MemoryScope.PROJECT, project_id="B")
    index.upsert("g", _unit({0: 1.0, 1: 0.1}), scope=MemoryScope.GLOBAL, project_id=None)

    # A chat in project A sees only the global row; B's 20 nearer rows are
    # forbidden and must not take g's single slot.
    from_a = index.query(axis, project_id="A", top_k=1)
    assert [hit.memory_id for hit in from_a] == ["g"]

    # A no-project chat likewise sees only the global row, never a project row.
    from_none = index.query(axis, project_id=None, top_k=1)
    assert [hit.memory_id for hit in from_none] == ["g"]

    # A chat in project B sees its own rows first (they are nearest), and the
    # global row is still a candidate at a wider cut.
    from_b = index.query(axis, project_id="B", top_k=21)
    assert "g" in {hit.memory_id for hit in from_b}
    assert len([hit for hit in from_b if hit.memory_id.startswith("b")]) == 20


def test_no_project_chat_sees_only_global(index: VectorIndex) -> None:
    """A no-project chat sees global rows only, never any project row (spec 2.2)."""
    index.upsert("global", _unit({0: 1.0}), scope=MemoryScope.GLOBAL, project_id=None)
    index.upsert("proj", _unit({0: 1.0}), scope=MemoryScope.PROJECT, project_id="A")

    hits = index.query(_unit({0: 1.0}), project_id=None, top_k=10)
    assert {hit.memory_id for hit in hits} == {"global"}


def test_end_to_end_with_deterministic_embedder(index: VectorIndex) -> None:
    """Embedding text and indexing it round-trips to a nearest-neighbor hit."""
    embedder = DeterministicEmbedder()
    facts = {
        "prefers metric units": "u1",
        "deploys on tuesdays": "u2",
        "likes strong coffee": "u3",
    }
    for text, memory_id in facts.items():
        (vector,) = embedder.embed([text])
        index.upsert(memory_id, vector, scope=MemoryScope.GLOBAL, project_id=None)

    (query_vector,) = embedder.embed(["deploys on tuesdays"])
    hits = index.query(query_vector, project_id=None, top_k=3)
    assert hits[0].memory_id == "u2"
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-6)


def test_upsert_rejects_wrong_dimension(index: VectorIndex) -> None:
    """A vector of the wrong length is rejected at the boundary."""
    with pytest.raises(ValueError, match="768"):
        index.upsert("m", [1.0, 2.0, 3.0], scope=MemoryScope.GLOBAL, project_id=None)


def test_query_rejects_bad_arguments(index: VectorIndex) -> None:
    """A wrong-dimension query or a non-positive top-k is rejected."""
    with pytest.raises(ValueError, match="768"):
        index.query([1.0], project_id=None, top_k=5)
    with pytest.raises(ValueError, match="top_k"):
        index.query(_unit({0: 1.0}), project_id=None, top_k=0)


def test_upsert_enforces_scope_coupling(index: VectorIndex) -> None:
    """A global row with a project, or a project row without one, is rejected."""
    from orchestrator.memory import MemoryValidationError

    with pytest.raises(MemoryValidationError, match="global"):
        index.upsert("m", _unit({0: 1.0}), scope=MemoryScope.GLOBAL, project_id="A")
    with pytest.raises(MemoryValidationError, match="project"):
        index.upsert("m", _unit({0: 1.0}), scope=MemoryScope.PROJECT, project_id=None)


def test_build_vector_index_rejects_unknown_scheme() -> None:
    """An unrecognized URL scheme fails loudly, like build_store."""
    with pytest.raises(ValueError, match="unsupported DATABASE_URL scheme"):
        build_vector_index("mysql://localhost/db")


def test_build_vector_index_memory_literal() -> None:
    """The literal ``memory`` URL yields the in-memory index."""
    assert isinstance(build_vector_index("memory"), InMemoryVectorIndex)
