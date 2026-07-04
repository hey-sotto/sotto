# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The recall-quality harness and its regression gate (testing.md section 9b, issue #82).

Two things are proven here. First, the harness itself is correct: it loads a labeled
fixture, runs each query through scope-filtered retrieval, and computes recall@k,
precision@k, and MRR the textbook way, with hand-checked cases pinning the math.
Second, and this is the ``test:ci`` gate, the committed fixture run through the
deterministic :class:`~orchestrator.embedding.LexicalEmbedder` clears the pinned
metric floors, so an autonomous change that obviously breaks retrieval ranking trips
the wire (testing.md 9b: "fail if recall@5 drops below the pinned floor").

The fixture and the lexical embedder are what make this reproducible without a model.
The scope-leakage test (issue #81) could lean on exact-content queries because a hash
embedder only has locality at similarity 1.0; a recall harness needs paraphrase-style
queries to land near their target, which is exactly what the lexical (bag-of-words)
embedder provides: shared vocabulary drives similarity, deterministically.
"""

from __future__ import annotations

from orchestrator.embedding import Embedder, LexicalEmbedder
from orchestrator.memory import MemoryScope
from orchestrator.memory_recall import (
    MRR_FLOOR,
    RECALL_AT_1_FLOOR,
    RECALL_AT_5_FLOOR,
    FixtureMemory,
    FixtureQuery,
    QueryEvaluation,
    RecallDataset,
    evaluate,
    format_report,
    load_dataset,
)

# --- The lexical embedder: deterministic, network-free, with real locality. ----


def test_lexical_embedder_is_a_structural_embedder() -> None:
    """The lexical embedder satisfies the Embedder protocol structurally."""
    assert isinstance(LexicalEmbedder(), Embedder)


def test_lexical_embedder_is_deterministic() -> None:
    """The same text always embeds to the same vector (reproducible in CI)."""
    embedder = LexicalEmbedder()
    (first,) = embedder.embed(["the deploy window is on tuesday"])
    (second,) = embedder.embed(["the deploy window is on tuesday"])
    assert first == second


def test_lexical_embedder_gives_shared_vocabulary_locality() -> None:
    """Shared distinctive words pull two texts nearer than unrelated ones.

    This is the property the recall harness relies on: a paraphrase that shares the
    memory's content words lands closer to it than an unrelated memory does, unlike
    a plain content hash which is near only at an exact match.
    """
    embedder = LexicalEmbedder()
    (query,) = embedder.embed(["when is the deploy window"])
    (target,) = embedder.embed(["the deploy window is tuesday evening"])
    (other,) = embedder.embed(["the dog visits the veterinarian on maple street"])

    def cosine(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert cosine(query, target) > cosine(query, other)


def test_lexical_embedder_has_locked_dimension_and_unit_norm() -> None:
    """Every vector has the locked dimension and unit norm, like every embedder."""
    from orchestrator.memory import EMBEDDING_DIM

    (vector,) = LexicalEmbedder().embed(["a memory about coffee"])
    assert len(vector) == EMBEDDING_DIM
    assert sum(component * component for component in vector) > 0.99


# --- Metric arithmetic pinned on a hand-built dataset. -------------------------


def _tiny_dataset() -> RecallDataset:
    """A three-memory, two-query dataset with hand-checkable relevance."""
    return RecallDataset(
        memories=(
            FixtureMemory(id="m-coffee", content="drinks decaf coffee", scope=MemoryScope.GLOBAL),
            FixtureMemory(
                id="m-sister", content="sister maria birthday may", scope=MemoryScope.GLOBAL
            ),
            FixtureMemory(
                id="m-allergy", content="allergic peanuts shellfish", scope=MemoryScope.GLOBAL
            ),
        ),
        queries=(
            FixtureQuery(query="what coffee do they drink", relevant=("m-coffee",)),
            FixtureQuery(query="when is my sister birthday", relevant=("m-sister",)),
        ),
    )


def test_evaluate_reports_the_named_metrics_and_labels_the_source() -> None:
    """evaluate computes recall@k, precision@k, and MRR and labels the embedder."""
    report = evaluate(_tiny_dataset(), LexicalEmbedder(), source="fake", ks=(1, 3))
    assert report.source == "fake"
    assert report.embedder_model == "lexical-embedder@1"
    assert report.num_memories == 3
    assert report.num_queries == 2
    assert set(report.recall_at_k) == {1, 3}
    assert set(report.precision_at_k) == {1, 3}
    # Two well-separated queries: each target is the nearest neighbor, so every
    # metric is perfect on this tiny, hand-built set.
    assert report.recall_at_k[1] == 1.0
    assert report.mrr == 1.0


def test_query_evaluation_metric_math_is_textbook() -> None:
    """recall@k, precision@k, and reciprocal rank match their definitions."""
    # One relevant id, found at rank 2 (0-indexed rank 1) of the ranked list.
    evaluation = QueryEvaluation(
        query=FixtureQuery(query="q", relevant=("target",)),
        ranked=("distractor", "target", "other"),
    )
    assert evaluation.recall_at(1) == 0.0
    assert evaluation.recall_at(2) == 1.0
    assert evaluation.precision_at(1) == 0.0
    assert evaluation.precision_at(2) == 0.5
    assert evaluation.reciprocal_rank == 0.5


def test_reciprocal_rank_is_zero_when_nothing_relevant_retrieved() -> None:
    """A query whose relevant memory never surfaces contributes 0 to the MRR."""
    evaluation = QueryEvaluation(
        query=FixtureQuery(query="q", relevant=("missing",)),
        ranked=("a", "b", "c"),
    )
    assert evaluation.reciprocal_rank == 0.0
    assert evaluation.recall_at(3) == 0.0


def test_precision_at_non_positive_k_is_zero_not_a_zero_division() -> None:
    """A non-positive k has no denominator, so precision scores 0.0, never raises."""
    evaluation = QueryEvaluation(
        query=FixtureQuery(query="q", relevant=("target",)),
        ranked=("target",),
    )
    assert evaluation.precision_at(0) == 0.0
    assert evaluation.precision_at(-1) == 0.0


# --- Scope filtering: the harness measures recall within the scope boundary. ---


def test_evaluate_honors_the_scope_boundary() -> None:
    """A project query never recalls, nor is scored against, another project's memory.

    The harness runs retrieval through the same scope pre-filter as production, so a
    query scoped to project W cannot be rescued by a same-worded memory in project H.
    """
    dataset = RecallDataset(
        memories=(
            FixtureMemory(
                id="w-secret",
                content="the launch code is alpha seven",
                scope=MemoryScope.PROJECT,
                project_id="W",
            ),
            FixtureMemory(
                id="h-secret",
                content="the launch code is alpha seven",
                scope=MemoryScope.PROJECT,
                project_id="H",
            ),
        ),
        queries=(
            FixtureQuery(query="what is the launch code", relevant=("w-secret",), project_id="W"),
        ),
    )
    report = evaluate(dataset, LexicalEmbedder(), source="fake", ks=(1,))
    (evaluation,) = report.per_query
    # Only the in-scope W memory can appear; the identically worded H memory is
    # pre-filtered out and never occupies a rank.
    assert "h-secret" not in evaluation.ranked
    assert report.recall_at_k[1] == 1.0


def test_evaluate_discriminates_between_keyword_overlapping_memories() -> None:
    """Recall measures discrimination, not mere keyword presence.

    Two same-scope memories both contain the query's keywords; only the one that
    shares more of them is relevant. A harness that scored keyword *presence* would
    call this a tie, so ranking the fuller match first is the signal the metrics
    must capture (the fixture leans on this with its wifi and window competitors).
    """
    dataset = RecallDataset(
        memories=(
            FixtureMemory(
                id="home-wifi",
                content="the home wifi password is inside the pantry door",
                scope=MemoryScope.GLOBAL,
            ),
            FixtureMemory(
                id="guest-wifi",
                content="the guest wifi network has no password",
                scope=MemoryScope.GLOBAL,
            ),
        ),
        queries=(FixtureQuery(query="what is the home wifi password", relevant=("home-wifi",)),),
    )
    report = evaluate(dataset, LexicalEmbedder(), source="fake", ks=(1,))
    (evaluation,) = report.per_query
    # The competitor shares "wifi" and "password" but not "home"; the target must
    # still rank first, so recall@1 is perfect only because retrieval discriminates.
    assert evaluation.ranked[0] == "home-wifi"
    assert report.recall_at_k[1] == 1.0


# --- The committed fixture and its packaged loader. ----------------------------


def test_load_dataset_reads_the_packaged_fixture() -> None:
    """The default fixture ships in the repo and parses into a non-trivial dataset."""
    dataset = load_dataset()
    assert len(dataset.memories) >= 10
    assert len(dataset.queries) >= 10
    # Every query points at relevant ids that exist among the memories, so the
    # fixture is internally consistent and a typo cannot silently zero a metric.
    memory_ids = {memory.id for memory in dataset.memories}
    for query in dataset.queries:
        assert query.relevant, f"query {query.query!r} has no relevant memory"
        for relevant_id in query.relevant:
            assert relevant_id in memory_ids, (
                f"query {query.query!r} names unknown id {relevant_id!r}"
            )


def test_format_report_is_human_readable_and_labels_the_source() -> None:
    """The printed report names the metrics and the embedder that produced them."""
    report = evaluate(load_dataset(), LexicalEmbedder(), source="fake")
    text = format_report(report)
    assert "recall@1" in text
    assert "recall@5" in text
    assert "MRR" in text
    # The metric source must be visible so a reader never confuses a fake-embedder
    # run with a real-embedder one (acceptance criterion 4).
    assert "fake" in text
    assert "lexical-embedder@1" in text


# --- The CI regression gate (testing.md 9b: a tripwire, not a quality target). --


def test_committed_fixture_clears_the_pinned_floors() -> None:
    """The fixture + lexical embedder stay above the pinned floors (the CI gate).

    This is the regression tripwire. It fails only when a retrieval change drops
    recall or MRR below the documented baseline, catching an obviously broken change
    without claiming the recall is good enough to ship (that is a human call).
    """
    report = evaluate(load_dataset(), LexicalEmbedder(), source="fake")
    assert report.recall_at_k[1] >= RECALL_AT_1_FLOOR, (
        f"recall@1 {report.recall_at_k[1]:.3f} fell below the pinned floor "
        f"{RECALL_AT_1_FLOOR}; retrieval ranking regressed (testing.md 9b)"
    )
    assert report.recall_at_k[5] >= RECALL_AT_5_FLOOR, (
        f"recall@5 {report.recall_at_k[5]:.3f} fell below the pinned floor "
        f"{RECALL_AT_5_FLOOR}; retrieval ranking regressed (testing.md 9b)"
    )
    assert report.mrr >= MRR_FLOOR, (
        f"MRR {report.mrr:.3f} fell below the pinned floor {MRR_FLOOR}; "
        f"retrieval ranking regressed (testing.md 9b)"
    )
