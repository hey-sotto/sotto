# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The memory recall-quality harness (docs/specs/testing.md section 9b, issue #82).

Retrieval quality is "did the memory that should have surfaced actually surface, and
how highly ranked was it." This module turns that question into a repeatable number:
it loads a labeled fixture of (memory, query, relevant-ids) triples, seeds them into
the scope-filtered vector index, runs each query through retrieval, and reports
recall@k, precision@k, and MRR over the set. Because the whole path is deterministic
(the fixture is fixed and the default embedder is the network-free
:class:`~orchestrator.embedding.LexicalEmbedder`), the same numbers come out on every
machine, so a floor on them is a real regression tripwire.

Two things this harness is and is not (testing.md section 9b):

- It IS a ``test:ci`` tripwire. :func:`evaluate` over the committed fixture with the
  fake embedder must clear the pinned floors (:data:`RECALL_AT_1_FLOOR` and friends);
  the gate lives in ``tests/test_memory_recall.py``. A change that obviously breaks
  ranking trips it.
- It is NOT a quality certificate. The floor is a tripwire, not a target, and the
  fake embedder is a lexical stand-in, not the real model. "Recall good enough to
  ship" is a human call made against the real embedder (the ``--embedder real`` run
  here, a ``test:hardware``/``test:manual`` acceptance step), never an autonomous one.

The retrieval it measures is the real one: the scope pre-filter of
:class:`~orchestrator.vector_index.VectorIndex` runs before the rank cut, so a query
scoped to one project is never scored against another project's memory (memory.md
section 2). The harness measures recall *within* the scope boundary, never across it.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from orchestrator.embedding import Embedder, LexicalEmbedder
from orchestrator.memory import MemoryScope
from orchestrator.store import ProjectId
from orchestrator.vector_index import InMemoryVectorIndex

# The k values the report covers. recall@1 and recall@5 plus MRR are the metrics the
# spec names (testing.md 9b); recall@3 rounds out the curve between them.
DEFAULT_KS: tuple[int, ...] = (1, 3, 5)

# Pinned regression floors for the committed fixture under the lexical embedder
# (testing.md 9b). The fixture ranks every target first, so observed
# recall@1 = recall@5 = MRR = 1.0; the floors sit a small band below that so each is
# a live tripwire (recall@1 trips at 3 of 14 targets leaving rank 1, recall@5 at 2
# vanishing from the top 5, MRR on a broad rank-1 to rank-2 demotion), not a quality
# bar. Raising them tightens the tripwire; a legitimate fixture change re-measures them.
RECALL_AT_1_FLOOR = 0.85
RECALL_AT_5_FLOOR = 0.90
MRR_FLOOR = 0.80

# The fixture shipped with the package, so both the CLI and the gate load the same
# labeled data whether run from a source checkout or an installed wheel.
_FIXTURE_PACKAGE = "orchestrator.fixtures"
_FIXTURE_NAME = "memory_recall.json"


@dataclass(frozen=True, slots=True)
class FixtureMemory:
    """One labeled memory in the fixture (a row to seed and possibly recall).

    Arguments:
        id: Stable, human-readable id the queries reference as relevant. Unlike a
            live memory's UUID, this is authored so the fixture reads clearly.
        content: The memory text, embedded and ranked exactly as a real memory.
        scope: Global or project, the retrieval boundary (memory.md section 2).
        project_id: Owning project when scope is project, else None. Coupled to
            scope like every memory record.
    """

    id: str
    content: str
    scope: MemoryScope
    project_id: ProjectId | None = None


@dataclass(frozen=True, slots=True)
class FixtureQuery:
    """One labeled query and the memories it should recall.

    Arguments:
        query: The query text, phrased to share surface vocabulary with its target
            so the lexical embedder ranks it, not to trick the reader.
        relevant: The ids of the memories a correct retrieval should surface. Most
            queries name exactly one; several are allowed.
        project_id: The querying chat's project, or None for a no-project chat. The
            scope pre-filter uses it, so a project query is only scored against its
            own project and global memories.
    """

    query: str
    relevant: tuple[str, ...]
    project_id: ProjectId | None = None


@dataclass(frozen=True, slots=True)
class RecallDataset:
    """A labeled corpus of memories and queries for the recall harness.

    Arguments:
        memories: The memories to seed, each with a stable id.
        queries: The queries to score, each naming its relevant memory ids.
        description: A short human note on what the fixture exercises.
    """

    memories: tuple[FixtureMemory, ...]
    queries: tuple[FixtureQuery, ...]
    description: str = ""


@dataclass(frozen=True, slots=True)
class QueryEvaluation:
    """One query's ranked retrieval and the metric math over it.

    Arguments:
        query: The scored query and its relevant ids.
        ranked: The retrieved memory ids in rank order (nearest first), already
            scope-filtered, so a forbidden memory is absent rather than present and
            penalized.
    """

    query: FixtureQuery
    ranked: tuple[str, ...]

    def recall_at(self, k: int) -> float:
        """Fraction of the relevant memories that appear in the top ``k``.

        Arguments:
            k: The rank cut.

        Returns:
            ``|relevant ∩ top-k| / |relevant|``, or 0.0 when the query names no
            relevant memory (a degenerate fixture row, not a retrieval outcome).
        """
        relevant = set(self.query.relevant)
        if not relevant:
            return 0.0
        found = relevant.intersection(self.ranked[:k])
        return len(found) / len(relevant)

    def precision_at(self, k: int) -> float:
        """Fraction of the top ``k`` retrieved memories that are relevant.

        Arguments:
            k: The rank cut. A non-positive cut has no denominator, so it scores 0.0
                rather than dividing by zero.

        Returns:
            ``|relevant ∩ top-k| / k``, or 0.0 when ``k`` is not positive.
        """
        if k <= 0:
            return 0.0
        relevant = set(self.query.relevant)
        found = relevant.intersection(self.ranked[:k])
        return len(found) / k

    @property
    def reciprocal_rank(self) -> float:
        """Reciprocal of the 1-based rank of the first relevant memory, else 0.0."""
        relevant = set(self.query.relevant)
        for position, memory_id in enumerate(self.ranked, start=1):
            if memory_id in relevant:
                return 1.0 / position
        return 0.0


@dataclass(frozen=True, slots=True)
class RecallReport:
    """The aggregate recall-quality metrics over a dataset.

    Arguments:
        embedder_model: The ``model_id`` of the embedder that produced the vectors,
            so a reader knows which vector space the metrics describe.
        source: A short label for the metric source, ``fake`` for the deterministic
            lexical embedder or ``real`` for the live model, kept prominent so a CI
            number is never mistaken for a real-model one (acceptance criterion 4).
        num_memories: How many memories were seeded.
        num_queries: How many queries were scored.
        ks: The rank cuts the recall/precision curves cover.
        recall_at_k: Mean recall at each k in ``ks``.
        precision_at_k: Mean precision at each k in ``ks``.
        mrr: Mean reciprocal rank over the queries.
        per_query: Each query's ranked result, for drill-down and the CLI report.
    """

    embedder_model: str
    source: str
    num_memories: int
    num_queries: int
    ks: tuple[int, ...]
    recall_at_k: dict[int, float]
    precision_at_k: dict[int, float]
    mrr: float
    per_query: tuple[QueryEvaluation, ...] = field(default_factory=tuple)


def load_dataset(path: Path | None = None) -> RecallDataset:
    """Load a labeled recall fixture, defaulting to the packaged one.

    The default fixture ships as package data so a source checkout and an installed
    wheel read the identical labeled corpus. A ``path`` overrides it for a local
    experiment against a hand-written fixture.

    Arguments:
        path: A fixture JSON file to load, or None for the packaged default.

    Returns:
        The parsed dataset.

    Raises:
        ValueError: If a memory omits its id/content/scope or a query omits its
            text, so a malformed fixture fails loudly rather than scoring as zero.
    """
    if path is not None:
        raw = json.loads(path.read_text(encoding="utf-8"))
    else:
        raw = json.loads(
            resources.files(_FIXTURE_PACKAGE).joinpath(_FIXTURE_NAME).read_text(encoding="utf-8")
        )
    return _parse_dataset(raw)


def _parse_dataset(raw: dict[str, object]) -> RecallDataset:
    """Parse a decoded fixture document into a :class:`RecallDataset`."""
    memories = tuple(_parse_memory(item) for item in _require_list(raw, "memories"))
    queries = tuple(_parse_query(item) for item in _require_list(raw, "queries"))
    description = str(raw.get("description", ""))
    return RecallDataset(memories=memories, queries=queries, description=description)


def _require_list(raw: dict[str, object], key: str) -> list[dict[str, object]]:
    """Return a required list-of-objects field, raising a clear error otherwise."""
    value = raw.get(key)
    if not isinstance(value, list):
        raise ValueError(f"recall fixture is missing a '{key}' list")
    return value


def _parse_memory(item: dict[str, object]) -> FixtureMemory:
    """Parse one fixture memory, requiring id, content, and a valid scope."""
    try:
        memory_id = str(item["id"])
        content = str(item["content"])
        scope = MemoryScope(str(item["scope"]))
    except (KeyError, ValueError) as exc:
        raise ValueError(f"malformed fixture memory {item!r}: {exc}") from exc
    project_raw = item.get("project_id")
    project_id = str(project_raw) if project_raw is not None else None
    return FixtureMemory(id=memory_id, content=content, scope=scope, project_id=project_id)


def _parse_query(item: dict[str, object]) -> FixtureQuery:
    """Parse one fixture query, requiring text and a relevant-id list."""
    try:
        query = str(item["query"])
    except KeyError as exc:
        raise ValueError(f"malformed fixture query {item!r}: missing 'query'") from exc
    relevant_raw = item.get("relevant", [])
    if not isinstance(relevant_raw, list):
        raise ValueError(f"fixture query {query!r} 'relevant' must be a list")
    relevant = tuple(str(rid) for rid in relevant_raw)
    project_raw = item.get("project_id")
    project_id = str(project_raw) if project_raw is not None else None
    return FixtureQuery(query=query, relevant=relevant, project_id=project_id)


def evaluate(
    dataset: RecallDataset,
    embedder: Embedder,
    *,
    source: str,
    ks: Sequence[int] = DEFAULT_KS,
) -> RecallReport:
    """Score a dataset's queries through scope-filtered retrieval (testing.md 9b).

    Seeds every fixture memory into an in-memory store and vector index (embedding
    with ``embedder``), then runs each query through the same scope pre-filter used
    in production and computes recall@k, precision@k, and MRR. The index is queried
    at a depth equal to the corpus size so the full in-scope ranking is available to
    every k, and the similarity floor and token budget are intentionally not applied
    here: this measures ranking quality, not the request-path budget cut.

    Arguments:
        dataset: The labeled memories and queries.
        embedder: The embedder under test. The deterministic lexical embedder for
            CI, or the live model for a local acceptance run.
        source: A short label recorded on the report, ``fake`` or ``real``.
        ks: The rank cuts to report recall and precision at.

    Returns:
        The aggregate report, with per-query detail attached.
    """
    # Only the vector index is needed: recall is measured on ranked memory ids, and
    # the index owns the same scope pre-filter as production (memory.md section 2),
    # so a separate MemoryStore would add nothing the metrics read. upsert validates
    # scope/project coupling, so a malformed fixture row still fails loudly here.
    index = InMemoryVectorIndex()
    for fixture_memory in dataset.memories:
        (vector,) = embedder.embed([fixture_memory.content])
        index.upsert(
            fixture_memory.id,
            vector,
            scope=fixture_memory.scope,
            project_id=fixture_memory.project_id,
        )

    # Rank against the whole corpus so recall@k is honest for every k up to the
    # corpus size; the scope pre-filter still excludes out-of-scope rows first.
    depth = max(len(dataset.memories), 1)
    evaluations: list[QueryEvaluation] = []
    for fixture_query in dataset.queries:
        (query_vector,) = embedder.embed([fixture_query.query])
        hits = index.query(query_vector, project_id=fixture_query.project_id, top_k=depth)
        ranked = tuple(hit.memory_id for hit in hits)
        evaluations.append(QueryEvaluation(query=fixture_query, ranked=ranked))

    ks = tuple(ks)
    recall_at_k = {k: _mean(evaluation.recall_at(k) for evaluation in evaluations) for k in ks}
    precision_at_k = {
        k: _mean(evaluation.precision_at(k) for evaluation in evaluations) for k in ks
    }
    mrr = _mean(evaluation.reciprocal_rank for evaluation in evaluations)
    return RecallReport(
        embedder_model=embedder.model_id,
        source=source,
        num_memories=len(dataset.memories),
        num_queries=len(dataset.queries),
        ks=ks,
        recall_at_k=recall_at_k,
        precision_at_k=precision_at_k,
        mrr=mrr,
        per_query=tuple(evaluations),
    )


def _mean(values: Iterable[float]) -> float:
    """Return the mean of an iterable of floats, or 0.0 when it is empty."""
    collected = list(values)
    if not collected:
        return 0.0
    return sum(collected) / len(collected)


def format_report(report: RecallReport) -> str:
    """Render a report as a plain-text block for the CLI (testing.md 9b).

    The source label and embedder model lead the block so a reader never mistakes a
    fake-embedder CI number for a real-model measurement (acceptance criterion 4).

    Arguments:
        report: The report to render.

    Returns:
        A multi-line, human-readable summary.
    """
    lines = [
        "SOTTO memory recall-quality report",
        f"  source:   {report.source}",
        f"  embedder: {report.embedder_model}",
        f"  memories: {report.num_memories}   queries: {report.num_queries}",
        "",
    ]
    for k in report.ks:
        lines.append(
            f"  recall@{k}:    {report.recall_at_k[k]:.3f}    "
            f"precision@{k}: {report.precision_at_k[k]:.3f}"
        )
    lines.append(f"  MRR:         {report.mrr:.3f}")
    return "\n".join(lines)


def _build_embedder(kind: str) -> tuple[Embedder, str]:
    """Build the embedder for a CLI ``--embedder`` choice and its source label.

    Arguments:
        kind: ``fake`` for the deterministic lexical embedder, or ``real`` for the
            configured live model (a local acceptance run, never CI).

    Returns:
        The embedder and the ``source`` label to stamp on the report.
    """
    if kind == "fake":
        return LexicalEmbedder(), "fake"
    # Imported lazily so a fake-embedder run never constructs an HTTP client.
    from orchestrator.config import load_embedding_config
    from orchestrator.embedding import OllamaEmbedder

    return OllamaEmbedder.from_config(load_embedding_config()), "real"


def main(argv: Sequence[str] | None = None) -> int:
    """Run the harness from the command line and print the report (issue #82).

    Wired as the ``sotto-memory-recall`` console script. With ``--embedder fake``
    (the default) it runs the deterministic, network-free path exactly as CI does;
    with ``--embedder real`` it dials the configured live embedder for a local
    acceptance measurement, and the printed report labels which was used.

    Arguments:
        argv: Command-line arguments, or None to read from ``sys.argv``.

    Returns:
        Process exit code: 0 always, since the CLI reports rather than gates (the
        gate is the pytest floor test, testing.md section 9b).
    """
    parser = argparse.ArgumentParser(
        prog="sotto-memory-recall",
        description="Measure SOTTO memory recall quality over a labeled fixture.",
    )
    parser.add_argument(
        "--embedder",
        choices=("fake", "real"),
        default="fake",
        help="fake: deterministic lexical embedder (CI). real: the configured live model (local).",
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=None,
        help="Path to a fixture JSON file. Defaults to the packaged fixture.",
    )
    args = parser.parse_args(argv)

    dataset = load_dataset(args.fixture)
    embedder, source = _build_embedder(args.embedder)
    report = evaluate(dataset, embedder, source=source)
    print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
