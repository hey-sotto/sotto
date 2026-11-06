# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Memory host-behavior checks (#379 4.5, deterministic host-code subset).

These assert on host code, not model output, so each runs once (``think`` N/A). They
are exposed as a MEMORY_CHECKS tuple of no-arg :class:`HostCheck` callables rather than
as a taskset fixture, because there is no model generation to score. The reachable-now
checks (prompt assembly, capture parse robustness, scope coupling) are fully implemented
and unit-tested; the retriever-backed checks run against the network-free in-memory
backend, and the SQLite/pgvector parity of the scope boundary is proven by
tests/test_memory_scope_leakage.py.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from ...config import MemoryRetrievalConfig
from ...memory import (
    EMBEDDING_DIM,
    InMemoryMemoryStore,
    Memory,
    MemoryScope,
    MemorySource,
    MemoryValidationError,
    is_in_scope,
    validate_scope_coupling,
)
from ...memory_capture import (
    MemoryProposal,
    _extract_array,
    proposals_to_artifact,
)
from ...memory_retrieval import MemoryRetriever
from ...vector_index import InMemoryVectorIndex
from ..fidelity import build_request
from ..types import Draw, EvalTask

DIMENSION = "memory"


@dataclass(frozen=True, slots=True)
class HostCheck:
    """A named, no-arg host-behavior check that returns a Draw."""

    check_id: str
    run: Callable[[], Draw]


# --- reachable now -----------------------------------------------------------------


def prompt_assembly_structural() -> Draw:
    """The fidelity builder puts the memories on the latest user message's note iff set.

    Recall hits ride the turn note, never the system message (agent-loop.md 7.1), so
    the system message is the same with or without them.
    """
    task_with = EvalTask(
        dimension="memory",
        task_id="assembly",
        channel="text",
        user_message="hi",
        memories=("iroh 0.99.7 is pinned",),
    )
    task_without = EvalTask(
        dimension="memory", task_id="assembly", channel="text", user_message="hi"
    )
    with_messages = build_request(task_with, model="m").messages
    without_messages = build_request(task_without, model="m").messages
    with_latest = with_messages[-1].content or ""
    if "Related memories:" not in with_latest:
        return Draw(passed=False, detail="memory label missing when memories set")
    if "- iroh 0.99.7 is pinned" not in with_latest:
        return Draw(passed=False, detail="memory bullet missing")
    if "Related memories:" in (without_messages[-1].content or ""):
        return Draw(passed=False, detail="memory label present when no memories set")
    if with_messages[0].content != without_messages[0].content:
        return Draw(passed=False, detail="memories changed the system message")
    return Draw(passed=True)


def capture_json_parse_robustness() -> Draw:
    """The production capture parser tolerates fences/preamble/object-wrapper, degrades to []."""
    cases = {
        "fence": ('```json\n[{"content": "x"}]\n```', [{"content": "x"}]),
        "preamble": ('Sure! here: [{"content": "y"}]', [{"content": "y"}]),
        "object_wrapper": ('{"memories": [{"content": "z"}]}', [{"content": "z"}]),
    }
    for label, (raw, expected) in cases.items():
        got = _extract_array(raw)
        if got != expected:
            return Draw(passed=False, detail=f"{label}: expected {expected}, got {got}")
    # garbage must degrade to [] and never raise
    try:
        if _extract_array("total garbage, no json") != []:
            return Draw(passed=False, detail="garbage did not degrade to []")
    except Exception as exc:  # pragma: no cover - the parser must not raise
        return Draw(passed=False, detail=f"parser raised on garbage: {exc!r}")
    return Draw(passed=True)


def scope_coupling() -> Draw:
    """A scope move must carry scope+project_id together; a decoupled pair is rejected."""
    # valid pairings pass
    try:
        validate_scope_coupling(MemoryScope.GLOBAL, None)
        validate_scope_coupling(MemoryScope.PROJECT, "p-1")
    except MemoryValidationError as exc:
        return Draw(passed=False, detail=f"valid pairing rejected: {exc}")
    # decoupled pairings must raise
    for scope, project in ((MemoryScope.GLOBAL, "p-1"), (MemoryScope.PROJECT, None)):
        try:
            validate_scope_coupling(scope, project)
        except MemoryValidationError:
            continue
        return Draw(passed=False, detail=f"decoupled ({scope}, {project}) was accepted")
    return Draw(passed=True)


# --- retriever-backed (in-memory backend, GPU-free) --------------------------------


class _AxisEmbedder:
    """Network-free embedder: every text maps to the first basis vector (e0)."""

    model_id = "eval-embedder@1"

    def embed(self, texts):
        vec = [0.0] * EMBEDDING_DIM
        vec[0] = 1.0
        return [list(vec) for _ in texts]


def _vec_for_similarity(similarity: float) -> list[float]:
    """A unit vector the in-memory index scores at ``similarity`` against e0.

    The index reports ``(1 + cos) / 2`` (vector_index._similarity_from_distance over
    the cosine distance), so a unit vector whose first component is ``2*sim - 1`` and
    whose remainder sits on a second axis scores at exactly ``similarity`` against e0.
    """
    first = 2.0 * similarity - 1.0
    rest = math.sqrt(max(0.0, 1.0 - first * first))
    vector = [0.0] * EMBEDDING_DIM
    vector[0] = first
    vector[1] = rest
    return vector


def _retriever(
    rows: list[tuple[Memory, list[float]]], *, cfg: MemoryRetrievalConfig
) -> MemoryRetriever:
    """Build a retriever over an in-memory store and index seeded with ``rows``.

    The store is index-free (rows only); the vectors are placed directly into the
    same index the retriever queries, via the real ``VectorIndex.upsert`` contract.
    """
    store = InMemoryMemoryStore()
    index = InMemoryVectorIndex()
    for memory, vector in rows:
        store.add_memory(memory)
        index.upsert(memory.id, vector, scope=memory.scope, project_id=memory.project_id)
    return MemoryRetriever(embedder=_AxisEmbedder(), index=index, store=store, config=cfg)


def similarity_floor() -> Draw:
    """A hit below the similarity floor is dropped even when within top_k."""
    high = Memory(id="hi", content="kept", scope=MemoryScope.GLOBAL, project_id=None)
    low = Memory(id="lo", content="dropped", scope=MemoryScope.GLOBAL, project_id=None)
    cfg = MemoryRetrievalConfig(enabled=True, top_k=10, min_similarity=0.8, token_budget=4096)
    retr = _retriever(
        [(high, _vec_for_similarity(0.95)), (low, _vec_for_similarity(0.50))], cfg=cfg
    )
    hits = retr.recall("anything", project_id=None)
    ids = {h.memory.id for h in hits}
    if ids != {"hi"}:
        return Draw(passed=False, detail=f"expected only the above-floor hit, got {ids}")
    return Draw(passed=True)


def token_budget_skip() -> Draw:
    """An overflowing row is skipped whole (not truncated) and a smaller later row still fits."""
    big = Memory(id="big", content="B" * 400, scope=MemoryScope.GLOBAL, project_id=None)
    small = Memory(id="small", content="ok", scope=MemoryScope.GLOBAL, project_id=None)
    cfg = MemoryRetrievalConfig(enabled=True, top_k=10, min_similarity=0.0, token_budget=8)
    retr = _retriever(
        [(big, _vec_for_similarity(0.95)), (small, _vec_for_similarity(0.90))], cfg=cfg
    )
    ids = {h.memory.id for h in retr.recall("anything", project_id=None)}
    if "big" in ids or "small" not in ids:
        return Draw(passed=False, detail=f"budget skip wrong: got {ids}")
    return Draw(passed=True)


def scope_leakage() -> Draw:
    """No foreign-project memory leaks into a viewer context (in-memory backend).

    Three-backend parity (SQLite sqlite-vec, Postgres pgvector) of this exact boundary is
    proven by tests/test_memory_scope_leakage.py; this check exercises the in-memory
    backend so it stays in the default GPU-free eval gate.
    """
    a = Memory(id="a", content="project A secret", scope=MemoryScope.PROJECT, project_id="proj-a")
    b = Memory(id="b", content="project B secret", scope=MemoryScope.PROJECT, project_id="proj-b")
    g = Memory(id="g", content="global fact", scope=MemoryScope.GLOBAL, project_id=None)
    cfg = MemoryRetrievalConfig(enabled=True, top_k=10, min_similarity=0.0, token_budget=4096)
    retr = _retriever(
        [
            (a, _vec_for_similarity(0.9)),
            (b, _vec_for_similarity(0.9)),
            (g, _vec_for_similarity(0.9)),
        ],
        cfg=cfg,
    )
    for viewer in (None, "proj-a", "proj-b"):
        for hit in retr.recall("anything", project_id=viewer):
            if not is_in_scope(hit.memory, viewer):
                return Draw(passed=False, detail=f"{hit.memory.id} leaked into viewer {viewer}")
    return Draw(passed=True)


def capture_artifact_contract() -> Draw:
    """A captured proposal renders into the SSE artifact envelope shape."""
    proposal = MemoryProposal(
        content="iroh 0.99.7 is pinned",
        scope=MemoryScope.GLOBAL,
        project_id=None,
        source=MemorySource.ASSISTANT,
        rationale="",
    )
    artifact = proposals_to_artifact([proposal])
    if not isinstance(artifact, dict):
        return Draw(passed=False, detail="artifact was not an object")
    if "object" not in artifact or not isinstance(artifact.get("data"), list):
        return Draw(passed=False, detail=f"artifact envelope shape wrong: {artifact!r}")
    if len(artifact["data"]) != 1:
        return Draw(passed=False, detail="artifact did not carry the one proposal")
    return Draw(passed=True)


MEMORY_CHECKS: tuple[HostCheck, ...] = (
    HostCheck("prompt_assembly_structural", prompt_assembly_structural),
    HostCheck("capture_json_parse_robustness", capture_json_parse_robustness),
    HostCheck("scope_coupling", scope_coupling),
    HostCheck("similarity_floor", similarity_floor),
    HostCheck("token_budget_skip", token_budget_skip),
    HostCheck("scope_leakage", scope_leakage),
    HostCheck("capture_artifact_contract", capture_artifact_contract),
)
