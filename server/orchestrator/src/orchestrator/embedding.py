# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Embedding interface and the self-hosted embedder (docs/specs/memory.md section 4).

The memory feature turns a piece of prose into a vector so recall can be a
similarity search. This module is the boundary that hides how that vector is
produced: an :class:`Embedder` protocol every backend speaks, a deterministic
network-free :class:`DeterministicEmbedder` the store and vector-index contract
tests build against, and a concrete :class:`OllamaEmbedder` that dials the
self-hosted EmbeddingGemma model through Ollama's OpenAI-compatible endpoint.

Every embedder returns L2-normalized vectors of :data:`~orchestrator.memory.EMBEDDING_DIM`
floats (spec section 4), so cosine and dot product agree and the similarity
threshold in the vector index stays stable regardless of which backend produced
the vector. The canonical embedding dimension (768) and the cosine metric are
locked in :mod:`orchestrator.memory` and :mod:`orchestrator.vector_index`
respectively, matching the contract.

The interface is synchronous to match the synchronous store and vector index it
serves: embedding happens inline on a memory write and once per turn on the
retrieval query, both inside the synchronous persistence path. The concrete
Ollama call is a single request and response, so a synchronous client fits.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

import httpx

from orchestrator.config import EmbeddingConfig
from orchestrator.memory import EMBEDDING_DIM

# Ollama exposes an OpenAI-compatible embeddings route, matching the chat client
# in orchestrator.model.backends.ollama which uses the same /v1 surface.
_EMBEDDINGS_PATH = "/v1/embeddings"

# An embedding request is a single round trip with no streaming, but a cold
# model load can still take several seconds, so the read timeout is generous
# while the connect timeout stays short.
_DEFAULT_TIMEOUT = httpx.Timeout(60.0, connect=10.0)


class EmbeddingError(RuntimeError):
    """The embedding backend failed or returned a wrong-shaped vector.

    Raised rather than returning a partial or mis-dimensioned result so a caller
    never silently stores a vector that does not match the locked dimension.
    """


def l2_normalize(vector: Sequence[float]) -> list[float]:
    """Return the L2-normalized copy of a vector (spec section 4).

    Normalizing at embed time is what lets the vector index treat cosine and dot
    product interchangeably and keep the similarity threshold stable. A zero
    vector has no direction to normalize, so it is returned as zeros rather than
    dividing by zero.

    Arguments:
        vector: The raw embedding components.

    Returns:
        A new list of the same length scaled to unit L2 norm, or all zeros when
        the input norm is zero.
    """
    norm = math.sqrt(sum(component * component for component in vector))
    if norm == 0.0:
        return [0.0] * len(vector)
    return [component / norm for component in vector]


@runtime_checkable
class Embedder(Protocol):
    """The mockable boundary every embedding backend implements.

    Implementations return one L2-normalized :data:`~orchestrator.memory.EMBEDDING_DIM`
    vector per input text, in input order, and expose the model id and revision
    that produced them so a stored row records which vector space it lives in
    (spec section 1.1, the ``embedding_model`` field).
    """

    @property
    def model_id(self) -> str:
        """The model id and revision recorded on rows this embedder writes."""
        ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch of texts into L2-normalized vectors, in input order."""
        ...


class DeterministicEmbedder:
    """A deterministic, network-free :class:`Embedder` for tests and local dev.

    It maps text to a stable pseudo-random unit vector by expanding a SHA-256
    stream seeded from the text bytes, so the same text always embeds to the same
    vector and different texts to different vectors. It carries no semantic
    meaning; it exists so the store and vector-index contract tests exercise the
    full embed-then-index path without a live model, exactly as the scripted
    model client does for the agent loop.
    """

    def __init__(
        self,
        *,
        dim: int = EMBEDDING_DIM,
        model_id: str = "fake-embedder@1",
    ) -> None:
        """Initialize the embedder.

        Arguments:
            dim: Output dimension, defaulting to the locked canonical dimension.
            model_id: The id recorded on rows this embedder writes.
        """
        self._dim = dim
        self._model_id = model_id

    @property
    def model_id(self) -> str:
        """The configured model id. See Embedder.model_id."""
        return self._model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed each text deterministically. See Embedder.embed."""
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        """Expand a hash stream into a normalized vector for one text."""
        components: list[float] = []
        counter = 0
        while len(components) < self._dim:
            digest = hashlib.sha256(f"{text}\x00{counter}".encode()).digest()
            # Two bytes per component gives a uint16 in [0, 65535], mapped into
            # [-1, 1) so the raw vector spans the origin before normalization.
            for offset in range(0, len(digest), 2):
                if len(components) >= self._dim:
                    break
                value = int.from_bytes(digest[offset : offset + 2], "big")
                components.append(value / 32768.0 - 1.0)
            counter += 1
        return l2_normalize(components)


# Common English function words dropped before hashing so a shared "the" or "is"
# does not pull a query toward every memory. Kept small and fixed so the lexical
# embedder stays deterministic and the recall fixture is designed against a stable
# vocabulary, not a large opinionated stoplist.
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "at",
        "for",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "do",
        "does",
        "did",
        "my",
        "your",
        "their",
        "our",
        "its",
        "i",
        "you",
        "they",
        "them",
        "it",
        "this",
        "that",
        "these",
        "those",
        "what",
        "when",
        "where",
        "who",
        "whom",
        "which",
        "how",
        "why",
        "only",
        "never",
        "after",
        "before",
        "with",
        "without",
        "per",
        "up",
        "down",
        "out",
        "over",
        "into",
        "has",
        "have",
        "had",
        "not",
        "no",
        "am",
        "so",
        "as",
        "by",
        "from",
        "if",
        "then",
        "than",
        "there",
        "here",
    }
)


def _tokenize(text: str) -> list[str]:
    """Split text into lowercased alphanumeric tokens, dropping stopwords.

    The tokenizer is the only text preprocessing the lexical embedder does, so it
    is deliberately simple and deterministic: fold case, break on any run of
    non-alphanumeric characters, and drop the fixed function-word stoplist so a
    shared "the" carries no similarity.

    Arguments:
        text: The text to tokenize.

    Returns:
        The content tokens, in order, stopwords removed.
    """
    token: list[str] = []
    tokens: list[str] = []
    for char in text.lower():
        if char.isalnum():
            token.append(char)
        elif token:
            tokens.append("".join(token))
            token.clear()
    if token:
        tokens.append("".join(token))
    return [t for t in tokens if t not in _STOPWORDS]


class LexicalEmbedder:
    """A deterministic bag-of-words :class:`Embedder` with real lexical locality.

    :class:`DeterministicEmbedder` is a whole-content hash: it has no locality, so
    only a query that is a memory's exact content lands near it. That is enough for
    the scope-leakage test but useless for measuring *recall*, which needs a
    paraphrase-style query to rank its target above unrelated memories. This
    embedder provides that by signed feature hashing (the hashing trick): each
    content token maps to one dimension with a hashed sign, and the vector is the
    normalized sum, so two texts that share distinctive words align on those
    dimensions and their cosine similarity rises with the overlap.

    It is the "small deterministic embedder" the recall-quality harness is built on
    (docs/specs/testing.md section 9b): reproducible with no model or network, yet
    producing a meaningful, rankable recall signal rather than only exact matches.
    It carries no real semantic understanding (synonyms and morphology do not
    match), so the fixture is written to share surface vocabulary with its targets.
    """

    def __init__(
        self,
        *,
        dim: int = EMBEDDING_DIM,
        model_id: str = "lexical-embedder@1",
    ) -> None:
        """Initialize the embedder.

        Arguments:
            dim: Output dimension, defaulting to the locked canonical dimension so
                the vectors drop straight into the same index as real ones.
            model_id: The id recorded on rows and reports this embedder produces.
        """
        self._dim = dim
        self._model_id = model_id

    @property
    def model_id(self) -> str:
        """The configured model id. See Embedder.model_id."""
        return self._model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed each text as a normalized signed bag of words. See Embedder.embed."""
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        """Hash a text's content tokens into a normalized signed sparse vector."""
        vector = [0.0] * self._dim
        for token in _tokenize(text):
            digest = hashlib.sha256(token.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self._dim
            # A separate hashed bit signs the contribution so token collisions on a
            # dimension cancel on average rather than always reinforcing, keeping
            # the hashing trick unbiased.
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        return l2_normalize(vector)


class OllamaEmbedder:
    """An :class:`Embedder` backed by Ollama's OpenAI-compatible embeddings API.

    This is the self-hosted adapter: it dials the EmbeddingGemma model Ollama
    serves on the Mac (spec section 4) and never leaves the box. Like the chat
    backend it is exercised in CI only through a mocked transport; a live run
    against a real Ollama is a gpu-marked, self-hosted concern.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        model_id: str | None = None,
        api_key: str = "",
        dim: int = EMBEDDING_DIM,
        http_client: httpx.Client | None = None,
    ) -> None:
        """Initialize the embedder.

        Arguments:
            base_url: Base URL of the Ollama-compatible backend, from config not
                hardcoded. A path prefix (for example a gateway proxy) is
                preserved, matching the chat backend.
            model: Backend tag sent as the request ``model``, for example the
                pullable ``embeddinggemma`` tag.
            model_id: The canonical id and revision recorded on rows, for example
                ``embeddinggemma:300m@1``. Defaults to ``model`` when omitted;
                kept distinct so a preprocessing change bumps the recorded id
                without changing the pull tag (spec section 4).
            api_key: Optional bearer token sent as ``Authorization: Bearer`` on
                every request. Empty for a direct Ollama.
            dim: Expected output dimension. A backend vector of any other length
                is rejected rather than stored.
            http_client: Optional injected client, used by tests. When omitted a
                client is created and owned by this instance.
        """
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._model_id = model_id if model_id is not None else model
        self._dim = dim
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
            self._client = httpx.Client(timeout=_DEFAULT_TIMEOUT, headers=headers)
            self._owns_client = True

    @classmethod
    def from_config(
        cls,
        config: EmbeddingConfig,
        *,
        http_client: httpx.Client | None = None,
    ) -> OllamaEmbedder:
        """Build an embedder from resolved settings (memory.md section 4).

        Arguments:
            config: The resolved embedding configuration, from
                :func:`orchestrator.config.load_embedding_config`.
            http_client: Optional injected client, used by tests.

        Returns:
            An embedder dialing the configured backend, recording the configured
            canonical model id on the rows it writes.
        """
        return cls(
            config.base_url,
            config.model,
            model_id=config.model_id,
            api_key=config.api_key,
            http_client=http_client,
        )

    @property
    def model_id(self) -> str:
        """The canonical recorded model id. See Embedder.model_id."""
        return self._model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch through the backend. See Embedder.embed.

        Arguments:
            texts: The texts to embed. An empty batch is a no-op returning an
                empty list, so a caller with nothing to embed never dials the
                backend.

        Returns:
            One L2-normalized vector per input text, in input order.

        Raises:
            EmbeddingError: If the backend is unreachable, returns a non-2xx
                status, returns a differently sized batch, or emits a vector
                whose length is not the expected dimension.
        """
        if not texts:
            return []
        body = {"model": self._model, "input": list(texts)}
        try:
            response = self._client.post(f"{self._base_url}{_EMBEDDINGS_PATH}", json=body)
        except httpx.HTTPError as exc:
            raise EmbeddingError(f"embedding backend unreachable: {exc}") from exc
        if response.status_code >= 400:
            raise EmbeddingError(f"embedding backend returned HTTP {response.status_code}")
        vectors = self._parse(response.json(), expected=len(texts))
        return vectors

    def _parse(self, payload: dict[str, Any], *, expected: int) -> list[list[float]]:
        """Validate and normalize the OpenAI-shaped embeddings response.

        Arguments:
            payload: The decoded response body.
            expected: The number of vectors the request should have produced.

        Returns:
            The normalized vectors in input order.

        Raises:
            EmbeddingError: If the batch size or any vector dimension is wrong.
        """
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != expected:
            raise EmbeddingError(
                f"embedding backend returned {len(data) if isinstance(data, list) else 0} "
                f"vectors for {expected} inputs"
            )
        vectors: list[list[float]] = []
        for item in data:
            raw = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(raw, list) or len(raw) != self._dim:
                raise EmbeddingError(
                    f"embedding backend returned a vector of length "
                    f"{len(raw) if isinstance(raw, list) else 0}, expected {self._dim}"
                )
            vectors.append(l2_normalize(raw))
        return vectors

    def close(self) -> None:
        """Close the underlying client if this instance owns it."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> OllamaEmbedder:
        """Enter a context, returning self."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Close an owned client on context exit."""
        self.close()
