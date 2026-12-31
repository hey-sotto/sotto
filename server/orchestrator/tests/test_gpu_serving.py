# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Live GPU serving tests for the selected model (issue #25).

These talk to a real Ollama on the Mac mini over its OpenAI-compatible endpoint,
so they are marked ``gpu`` and deselected from the default cloud suite
(``-m 'not gpu'``); they run only on the self-hosted Mac runner. They are the
real-hardware backing for the selected model and assert the same ModelClient
invariants the mocked suite asserts (docs/specs/agent-loop.md sections 3.3, 5,
11): ``health()`` is true against the live backend, a no-tool turn yields zero or
more ``TextDelta`` then exactly one ``Completed`` with ``finish_reason == "stop"``,
and the conformance ordering holds for both the scripted fake and the live
backend.

The backend URL and model tag come from the environment, never hardcoded, so the
same test runs against any reachable Ollama: ``OLLAMA_HOST`` (default loopback)
and ``SOTTO_MODEL``. With no ``SOTTO_MODEL`` the suite reuses a chat model the engine
already holds, else the recommended model in the packaged comparison
(:func:`~orchestrator.model.testing.live_test_model`), so a run never leaves a second
model resident on the mini.
"""

from __future__ import annotations

import functools
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from orchestrator.eval.packaged import load_comparison, recommended_tag
from orchestrator.model.backends.ollama import OllamaModelClient
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep, live_test_model
from orchestrator.model.types import (
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ToolCallEmitted,
)

pytestmark = pytest.mark.gpu

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")


@functools.cache
def _model_tag() -> str:
    """The model the live checks run on, read from the engine once per session."""
    resident: list[dict[str, Any]] = []
    installed: list[dict[str, Any]] = []
    try:
        resident = httpx.get(f"{OLLAMA_HOST}/api/ps", timeout=10).json().get("models") or []
        installed = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=10).json().get("models") or []
    except (httpx.HTTPError, ValueError):
        pass
    return live_test_model(
        os.environ.get("SOTTO_MODEL", ""), resident, installed, recommended_tag(load_comparison())
    )


# Gemma 4 emits reasoning tokens before visible content, so a trivial turn needs
# enough headroom to finish reasoning and still produce content under the cap.
_MAX_TOKENS = 512


def _trivial_request() -> ModelRequest:
    """A short, no-tool completion request used by the live checks."""
    return ModelRequest(
        model=_model_tag(),
        messages=[
            ModelMessage(
                role="user", content="In one short sentence, what is the capital of France?"
            )
        ],
        tools=[],
        temperature=0.0,
        max_tokens=_MAX_TOKENS,
    )


@pytest.fixture
async def live_client() -> AsyncIterator[OllamaModelClient]:
    """Yield an OllamaModelClient bound to the live backend, closed on teardown."""
    client = OllamaModelClient(base_url=OLLAMA_HOST)
    try:
        yield client
    finally:
        await client.aclose()


async def test_health_true_against_live_backend(live_client: OllamaModelClient) -> None:
    """health() returns True when pointed at the running mini."""
    assert await live_client.health() is True


async def test_stream_no_tool_turn_orders_text_then_one_completed_stop(
    live_client: OllamaModelClient,
) -> None:
    """A no-tool turn yields zero or more TextDelta then exactly one Completed/stop.

    This is the section 3.3 ordering contract exercised against real generation:
    no ToolCallEmitted on a no-tool turn, a single terminal Completed, and a
    ``stop`` finish reason with non-empty streamed content.
    """
    events = [event async for event in live_client.stream(_trivial_request())]

    completed_positions = [i for i, e in enumerate(events) if isinstance(e, Completed)]
    assert completed_positions == [len(events) - 1], "exactly one Completed, and it is last"
    assert not any(isinstance(e, ToolCallEmitted) for e in events), (
        "no tool calls on a no-tool turn"
    )
    assert all(isinstance(e, TextDelta) for e in events[:-1]), "only TextDelta precedes Completed"

    terminal = events[-1]
    assert isinstance(terminal, Completed)
    assert terminal.finish_reason == "stop"

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text.strip(), "expected non-empty streamed content from the live model"


def _scripted_factory() -> ScriptedModelClient:
    """A scripted client that yields text then a clean stop, no tools."""
    return ScriptedModelClient([ScriptedStep(text="The capital of France is Paris.")])


def _live_ollama_factory() -> OllamaModelClient:
    """A fresh live Ollama client against the configured backend."""
    return OllamaModelClient(base_url=OLLAMA_HOST)


# The same conformance, judged on the scripted fake and the live backend, so the
# fake cannot drift from real serving (issue #25 acceptance, agent-loop.md 11).
_CONFORMANCE_FACTORIES = [
    pytest.param(_scripted_factory, id="scripted"),
    pytest.param(_live_ollama_factory, id="ollama-live"),
]


@pytest.mark.parametrize("make_client", _CONFORMANCE_FACTORIES)
async def test_conformance_no_tool_ordering(make_client) -> None:
    """Both implementations honor the no-tool ordering and single-terminal rule."""
    client: ModelClient = make_client()
    try:
        events = [event async for event in client.stream(_trivial_request())]
    finally:
        aclose = getattr(client, "aclose", None)
        if aclose is not None:
            await aclose()

    last_text = max((i for i, e in enumerate(events) if isinstance(e, TextDelta)), default=-1)
    first_call = min(
        (i for i, e in enumerate(events) if isinstance(e, ToolCallEmitted)), default=len(events)
    )
    completed_positions = [i for i, e in enumerate(events) if isinstance(e, Completed)]

    assert last_text < first_call, "every TextDelta must precede every ToolCallEmitted"
    assert completed_positions == [len(events) - 1], "exactly one Completed, and it is last"

    terminal = events[-1]
    assert isinstance(terminal, Completed)
    assert terminal.finish_reason in {"stop", "length"}


async def test_the_boundary_anchor_makes_the_next_templated_turn_warm(
    live_client: OllamaModelClient,
) -> None:
    """One cold anchor, then one templated chat request that resumes from its checkpoint.

    The system message starts with a random nonce, so nothing cached can match it and the
    anchor reads the whole prompt. Asserts nothing about a second conversation: the engine's
    memory trim can remove the checkpoint, so it does not survive that.
    """
    nonce = uuid.uuid4().hex
    filler = " ".join(f"fact{n} is noted for the record." for n in range(250))
    system = ModelMessage(role="system", content=f"{nonce} You are a terse assistant. {filler}")

    def request(user: str, max_tokens: int) -> ModelRequest:
        return ModelRequest(
            model=_model_tag(),
            messages=[system, ModelMessage(role="user", content=user)],
            tools=[],
            temperature=0.0,
            max_tokens=max_tokens,
            expect_cold=True,
        )

    started = time.monotonic()
    await live_client.anchor_boundary(request("a", 1))
    cold = time.monotonic() - started

    started = time.monotonic()
    events = [event async for event in live_client.stream(request("Say hi.", 1))]
    warm = time.monotonic() - started

    assert isinstance(events[-1], Completed)
    assert events[-1].finish_reason in {"stop", "length"}
    assert warm < cold / 3, (
        f"the turn after the anchor took {warm:.1f}s, the cold anchor {cold:.1f}s"
    )
