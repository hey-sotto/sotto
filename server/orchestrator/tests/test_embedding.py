# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the embedding interface and backends (docs/specs/memory.md section 4).

Covers the deterministic fake every store and vector-index test builds against,
the L2-normalization contract, and the self-hosted Ollama adapter exercised
through a mocked transport so no live model is touched.
"""

from __future__ import annotations

import math

import httpx
import pytest

from orchestrator.config import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_MODEL_ID,
    EmbeddingConfig,
    load_embedding_config,
)
from orchestrator.embedding import (
    DeterministicEmbedder,
    Embedder,
    EmbeddingError,
    OllamaEmbedder,
    l2_normalize,
)
from orchestrator.memory import EMBEDDING_DIM


def _norm(vector: list[float]) -> float:
    """Return the L2 norm of a vector."""
    return math.sqrt(sum(component * component for component in vector))


def test_l2_normalize_scales_to_unit_norm() -> None:
    """A non-zero vector normalizes to unit L2 norm (spec section 4)."""
    normalized = l2_normalize([3.0, 4.0])
    assert _norm(normalized) == pytest.approx(1.0)
    assert normalized == pytest.approx([0.6, 0.8])


def test_l2_normalize_zero_vector_stays_zero() -> None:
    """A zero vector has no direction, so it normalizes to zeros, not NaN."""
    assert l2_normalize([0.0, 0.0, 0.0]) == [0.0, 0.0, 0.0]


def test_deterministic_embedder_is_a_structural_embedder() -> None:
    """The fake satisfies the Embedder protocol structurally."""
    assert isinstance(DeterministicEmbedder(), Embedder)


def test_deterministic_embedder_dimension_and_normalization() -> None:
    """Every fake vector has the locked dimension and unit norm."""
    vectors = DeterministicEmbedder().embed(["a memory", "another memory"])
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == EMBEDDING_DIM
        assert _norm(vector) == pytest.approx(1.0)


def test_deterministic_embedder_is_stable_and_distinct() -> None:
    """The same text embeds identically; different texts embed differently."""
    embedder = DeterministicEmbedder()
    (first,) = embedder.embed(["stable"])
    (again,) = embedder.embed(["stable"])
    (other,) = embedder.embed(["different"])
    assert first == again
    assert first != other


def test_deterministic_embedder_empty_batch() -> None:
    """An empty batch returns an empty list without inventing a vector."""
    assert DeterministicEmbedder().embed([]) == []


def test_deterministic_embedder_reports_its_model_id() -> None:
    """The fake exposes the id it would record on rows."""
    assert DeterministicEmbedder(model_id="fake@2").model_id == "fake@2"


def _mock_ollama(
    handler,
) -> httpx.Client:
    """Build an httpx.Client whose transport is a request handler."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ollama_embedder_normalizes_and_orders() -> None:
    """The adapter posts to the OpenAI embeddings route and normalizes results."""
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        import json

        captured["body"] = json.loads(request.content)
        # Two raw, non-unit vectors; the adapter must normalize them.
        raw = [[3.0, 4.0] + [0.0] * (EMBEDDING_DIM - 2), [0.0, 0.0] + [0.0] * (EMBEDDING_DIM - 2)]
        raw[1][5] = 2.0
        return httpx.Response(200, json={"data": [{"embedding": raw[0]}, {"embedding": raw[1]}]})

    with _mock_ollama(handler) as client:
        embedder = OllamaEmbedder(
            "http://backend:11434", "embeddinggemma", model_id="emb@1", http_client=client
        )
        vectors = embedder.embed(["one", "two"])

    assert captured["url"] == "http://backend:11434/v1/embeddings"
    assert captured["body"] == {"model": "embeddinggemma", "input": ["one", "two"]}
    assert embedder.model_id == "emb@1"
    assert len(vectors) == 2
    for vector in vectors:
        assert _norm(vector) == pytest.approx(1.0)


def test_ollama_embedder_empty_batch_never_dials() -> None:
    """An empty batch short-circuits without a request."""

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("empty batch must not dial the backend")

    with _mock_ollama(handler) as client:
        assert OllamaEmbedder("http://backend", "m", http_client=client).embed([]) == []


def test_ollama_embedder_rejects_wrong_dimension() -> None:
    """A vector of the wrong length is rejected, never stored."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [1.0, 2.0, 3.0]}]})

    with _mock_ollama(handler) as client:
        embedder = OllamaEmbedder("http://backend", "m", http_client=client)
        with pytest.raises(EmbeddingError, match="length"):
            embedder.embed(["x"])


def test_ollama_embedder_rejects_wrong_batch_size() -> None:
    """A backend that returns fewer vectors than inputs is an error."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [0.0] * EMBEDDING_DIM}]})

    with _mock_ollama(handler) as client:
        embedder = OllamaEmbedder("http://backend", "m", http_client=client)
        with pytest.raises(EmbeddingError, match="vectors for 2 inputs"):
            embedder.embed(["a", "b"])


def test_ollama_embedder_maps_http_error() -> None:
    """A non-2xx status becomes an EmbeddingError rather than leaking upward."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    with _mock_ollama(handler) as client:
        embedder = OllamaEmbedder("http://backend", "m", http_client=client)
        with pytest.raises(EmbeddingError, match="HTTP 503"):
            embedder.embed(["x"])


def test_ollama_embedder_maps_transport_error() -> None:
    """A transport failure becomes an EmbeddingError."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with _mock_ollama(handler) as client:
        embedder = OllamaEmbedder("http://backend", "m", http_client=client)
        with pytest.raises(EmbeddingError, match="unreachable"):
            embedder.embed(["x"])


def test_from_config_carries_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The config-driven constructor records the canonical id from settings."""
    monkeypatch.delenv("SOTTO_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("SOTTO_EMBEDDING_MODEL_ID", raising=False)
    config = load_embedding_config()
    assert config.model == DEFAULT_EMBEDDING_MODEL
    assert config.model_id == DEFAULT_EMBEDDING_MODEL_ID

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [0.0] * EMBEDDING_DIM}]})

    with _mock_ollama(handler) as client:
        embedder = OllamaEmbedder.from_config(config, http_client=client)
        assert embedder.model_id == DEFAULT_EMBEDDING_MODEL_ID
        assert embedder.embed(["x"]) == [[0.0] * EMBEDDING_DIM]


def test_embedding_config_reads_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Environment overrides flow into the resolved config."""
    monkeypatch.setenv("SOTTO_EMBEDDING_MODEL", "custom-embed")
    monkeypatch.setenv("SOTTO_EMBEDDING_MODEL_ID", "custom-embed@3")
    config = EmbeddingConfig(
        base_url="http://x",
        model="custom-embed",
        model_id="custom-embed@3",
    )
    resolved = load_embedding_config()
    assert resolved.model == config.model
    assert resolved.model_id == config.model_id
