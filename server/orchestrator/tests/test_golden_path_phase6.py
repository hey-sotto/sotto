# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Phase 6 golden-path end-to-end test (testing.md sections 8 and 9, issue #90).

This is the single automated test that proves the Phase 6 global-memory loop is
real end to end: a salient fact captured in one conversation is recalled and
injected into the prompt of a *later, unrelated* chat in the same scope (the
latest user message's turn note, agent-loop.md 7.1),
and it never surfaces in a chat the scope does not include.

The whole request path is exercised through the public HTTP surface, not a unit
seam: the conversation runs through ``POST /v1/chat/completions``, the confirmed
capture is written through the management API ``POST /v1/memories`` (the write
side the propose-then-confirm flow lands on, memory.md section 7), and recall is
observed where it actually matters, in the prompt the model backend receives. The
management store and the request-path retriever share one embedder and one
scope-filtered vector index (the way ``main._build_memory_stack`` wires
them when memory is enabled), so a memory created over the API embeds into exactly
the index a later turn's recall reads.

Everything is network- and GPU-free: the deterministic :class:`LexicalEmbedder`
stands in for EmbeddingGemma (it is the "fake embedder" the recall harness is
built on, testing.md section 9b, and gives paraphrase-style queries real lexical
locality), and the model backend is the scripted fake. The whole flow is therefore
``test:ci`` and a runner can close on it (testing.md section 2).

The test runs against every vector backend: the parametrized ``index`` fixture
covers the in-memory double and the real ``sqlite-vec`` backend on a bare ``uv run
pytest`` and adds the real ``pgvector`` backend in CI where ``SOTTO_TEST_PG_URL``
is set, so the capture-then-recall and allow/deny decisions are proven identical
across backends (memory.md section 8). The adversarial *no-leak*
guarantee across many crafted queries lives in ``test_memory_scope_leakage.py``;
this file is the one cohesive golden path the issue queue points at, so keep it
readable as the phase-6 acceptance narrative.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.chat_titles import is_title_request
from orchestrator.config import MemoryRetrievalConfig
from orchestrator.db import to_sync_url
from orchestrator.embedding import LexicalEmbedder
from orchestrator.main import app, get_model_client
from orchestrator.memory import InMemoryMemoryStore
from orchestrator.memory_retrieval import MemoryRetriever
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.sql_store import build_store
from orchestrator.vector_index import (
    InMemoryVectorIndex,
    VectorIndex,
    build_vector_index,
)

# The two salient facts captured in this golden path. Each shares surface
# vocabulary with its recall query so recall is realistic (memory.md section 4:
# LexicalEmbedder, like a real embedder, needs the query to overlap its target),
# and the two facts share no distinctive word, so scope isolation is what keeps
# them apart rather than an accidental cross-similarity.
WORK_FACT = "The launch is on the 14th."
HOME_FACT = "The dog's vet is Dr. Lee."

# The fixed reply the scripted model returns for every turn. Its content is
# irrelevant to the assertions, which read the *prompt* the model was handed.
FAKE_REPLY = "Got it."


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

    Mirrors the scope-leakage suite's arrangement so the golden path runs the
    memory and SQLite legs on a bare ``uv run pytest`` and adds the Postgres leg
    in CI, where ``SOTTO_TEST_PG_URL`` is set (testing.md AC: both vector backends).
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


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def memory_stack(index: VectorIndex, monkeypatch: pytest.MonkeyPatch) -> ScriptedModelClient:
    """Wire the app with a shared, recall-enabled memory stack and a fake model.

    The management store and the request-path retriever share one embedder and the
    parametrized index, exactly as ``main._build_memory_stack`` wires them when
    ``SOTTO_MEMORY_ENABLED`` is set: a create over ``POST /v1/memories`` embeds into
    the same index a later turn's recall reads. Recall is maximally permissive
    (floor 0, generous top_k and token budget) so the golden path turns on scope and
    capture, never on a threshold happening to admit or drop a row. The chat store is
    a fresh in-memory backend so projects and chats created in the test resolve, and
    the default-project cache is reset.

    Returns:
        The scripted model backend, whose recorded calls carry the prompt
        each turn was handed.
    """
    embedder = LexicalEmbedder()
    memory_store = InMemoryMemoryStore(embedder=embedder, index=index)
    config = MemoryRetrievalConfig(
        enabled=True, top_k=6, min_similarity=0.0, token_budget=1_000_000
    )
    retriever = MemoryRetriever(embedder=embedder, index=index, store=memory_store, config=config)
    monkeypatch.setattr("orchestrator.main.memory_store", memory_store)
    monkeypatch.setattr("orchestrator.main._memory_retriever", retriever)
    monkeypatch.setattr("orchestrator.main.store", build_store("memory"))
    monkeypatch.setattr("orchestrator.main._default_project_id", None)

    backend = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text=FAKE_REPLY))
    app.dependency_overrides[get_model_client] = lambda: backend
    yield backend
    app.dependency_overrides.pop(get_model_client, None)


async def _create_project(client: httpx.AsyncClient, name: str) -> str:
    """Create a project through the REST surface and return its id."""
    response = await client.post("/v1/projects", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _create_chat(client: httpx.AsyncClient, project_id: str) -> str:
    """Create a chat in a project through the REST surface and return its id."""
    response = await client.post("/v1/chats", json={"project_id": project_id})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _capture_memory(client: httpx.AsyncClient, content: str, project_id: str) -> str:
    """Write a confirmed assistant-proposed project memory, returning its id.

    This is the write the propose-then-confirm capture flow lands on (memory.md
    section 7): the client issues the same ``POST /v1/memories`` with
    ``source: assistant`` once the user confirms the proposal.
    """
    response = await client.post(
        "/v1/memories",
        json={
            "content": content,
            "scope": "project",
            "project_id": project_id,
            "source": "assistant",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _prompt_for_turn(
    client: httpx.AsyncClient,
    backend: ScriptedModelClient,
    *,
    project_id: str | None,
    user_text: str,
) -> str:
    """Run one completion turn and return the prompt the model was handed.

    The prompt is every message's text, the system message first: recall hits ride
    the latest user message's note, never the system message.

    A fresh chat is created for each turn so recall is proven to cross the chat
    boundary (a *later, unrelated* chat), not merely to echo within one thread. A
    ``None`` project sends no routing headers, so the turn falls back to the default
    project (api.md section 7.3), an unrelated scope that owns neither seeded memory.
    """
    headers = {}
    if project_id is not None:
        chat_id = await _create_chat(client, project_id)
        headers = {"X-Sotto-Project-Id": project_id, "X-Sotto-Chat-Id": chat_id}

    before = len(backend.calls)
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": user_text}],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    # A turn that creates its chat also asks for the chat's title afterwards (#396);
    # the prompt under test is the reply's.
    replies = [call for call in backend.calls[before:] if not is_title_request(call)]
    assert len(replies) == 1
    return "\n\n".join(message.content or "" for message in replies[0].messages)


async def test_phase6_golden_path_capture_recall_and_scope(
    client: httpx.AsyncClient, memory_stack: ScriptedModelClient
) -> None:
    """Capture a fact, recall it in a later same-scope chat, never leak it (testing.md 8, 9).

    The full phase-6 slice through the public HTTP surface:

    1. Two projects exist (Work and Home), each with a conversation that produces a
       salient fact.
    2. Each fact is captured as a project-scoped memory via ``POST /v1/memories``.
    3. In a *new* Work chat, a later turn about the launch recalls the Work fact into
       its prompt and never the Home fact.
    4. In a *new* Home chat, a later turn about the vet recalls the Home fact and
       never the Work fact: scope holds symmetrically, not just in one direction.
    5. A chat in an unrelated project (the default fallback) asking the same launch
       question recalls neither project fact: a project memory never surfaces outside
       its own project.
    """
    backend = memory_stack

    # 1-2. Two projects, each with a conversation and its confirmed capture.
    work = await _create_project(client, "Work")
    home = await _create_project(client, "Home")

    work_chat = await _create_chat(client, work)
    said = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "Note that the launch is on the 14th."}],
        },
        headers={"X-Sotto-Project-Id": work, "X-Sotto-Chat-Id": work_chat},
    )
    assert said.status_code == 200

    await _capture_memory(client, WORK_FACT, work)
    await _capture_memory(client, HOME_FACT, home)

    # 3. A later, unrelated Work chat recalls the Work fact, not the Home fact.
    work_prompt = await _prompt_for_turn(
        client, backend, project_id=work, user_text="when is the launch?"
    )
    assert WORK_FACT in work_prompt
    assert HOME_FACT not in work_prompt

    # 4. A later Home chat recalls the Home fact, not the Work fact.
    home_prompt = await _prompt_for_turn(
        client, backend, project_id=home, user_text="who is the vet?"
    )
    assert HOME_FACT in home_prompt
    assert WORK_FACT not in home_prompt

    # 5. An unrelated project sees neither seeded memory (memory.md section 2.2).
    no_project_prompt = await _prompt_for_turn(
        client, backend, project_id=None, user_text="when is the launch?"
    )
    assert WORK_FACT not in no_project_prompt
    assert HOME_FACT not in no_project_prompt
