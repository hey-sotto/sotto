# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the prompt-cache anchor sent after a model is pinned.

The anchor is a background request whose prompt ends exactly at the boundary
between the system turn and the user turn, so the model runner keeps a cache
snapshot there and a real turn only reads its own user message (see
docs/specs/agent-loop.md section 7.3).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator import main, models_rest, panic
from orchestrator.agent import _DEFAULT_ASSEMBLER, SYSTEM_PROMPT
from orchestrator.chat_titles import is_title_request
from orchestrator.model.testing import FakeModelClient, ScriptedModelClient, ScriptedStep
from orchestrator.model.types import Completed, ModelEvent, ModelRequest
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import model_usage
from orchestrator.prompt_anchor import ANCHOR_TOKENS
from orchestrator.schemas import Usage


class AnchoringClient:
    """A model client that pins and streams, recording every anchor request.

    Attributes:
        pinned: The tags pinned, in order.
        requests: Every streamed request, in order.
        leases_seen: ``model_usage.in_use`` of each request's model while it streamed.
        stream_error: When set, ``stream`` raises it.
        gate: When set, ``stream`` waits on it first, so a test can hold an anchor open.
        cancelled: Set when a held stream was cancelled.
    """

    def __init__(self) -> None:
        self.pinned: list[str] = []
        self.requests: list[ModelRequest] = []
        self.leases_seen: list[int] = []
        self.stream_error: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.cancelled = asyncio.Event()
        self.installed: list[dict[str, Any]] = [
            {"name": "gemma4:26b", "size": 1, "modified_at": "2026-01-01T00:00:00Z"},
            {"name": "gemma4:31b", "size": 1, "modified_at": "2026-01-01T00:00:00Z"},
        ]

    async def pin(self, model: str) -> None:
        self.pinned.append(model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        self.requests.append(request)
        self.leases_seen.append(model_usage.in_use(request.model))
        if self.stream_error is not None:
            raise self.stream_error
        if self.gate is not None:
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        yield Completed("stop", Usage(prompt_tokens=1600, completion_tokens=1))

    async def health(self) -> bool:
        return True

    async def list_models(self) -> list[dict[str, Any]]:
        return self.installed

    async def loaded_models(self) -> list[dict[str, Any]]:
        return [{"name": tag, "size_vram": 1, "expires_at": None} for tag in self.pinned]

    async def unload(self, model: str) -> None:
        return None

    async def pull(self, model: str) -> AsyncIterator[dict[str, Any]]:
        yield {"status": "success"}


@pytest.fixture
def anchoring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AnchoringClient:
    """Route the startup pin and the switch through one anchoring client."""
    fake = AnchoringClient()
    monkeypatch.setattr(main, "_startup_pin_client", lambda: fake)
    monkeypatch.setattr(main, "_anchor_after_unlock", None)
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.setenv("SOTTO_MODEL", "pinned:tag")
    main.app.dependency_overrides[models_rest.get_model_management_client] = lambda: fake
    return fake


@pytest.fixture(autouse=True)
def healthy_backend() -> Iterator[None]:
    """Answer the readiness backend check without a real engine."""
    main.app.dependency_overrides[main.get_model_client] = lambda: FakeModelClient(healthy=True)
    yield
    main.app.dependency_overrides.clear()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _startup_finished() -> None:
    """Wait for the startup pin and the anchor it started."""
    task = main._startup_pin_task
    assert task is not None
    await task
    await models_rest.wait_for_pending_anchors()


def _assert_anchor(request: ModelRequest, model: str) -> None:
    """An anchor ends at the system/user boundary: a system turn and a one-token user turn."""
    assert request.model == model
    assert request.max_tokens == 1
    assert [m.role for m in request.messages] == ["system", "user"]
    assert request.messages[0].content.startswith(SYSTEM_PROMPT)
    assert "## Current context" in request.messages[0].content
    assert request.messages[-1].content in ANCHOR_TOKENS
    assert len(request.messages[-1].content) == 1
    # Its first read is cold by design, so it must not raise the cold-prompt warning.
    assert request.expect_cold is True


async def test_a_successful_startup_pin_anchors_the_cache(
    anchoring: AnchoringClient, caplog: pytest.LogCaptureFixture
) -> None:
    """After the pin, the anchor requests go out under the model's lease, and the time
    they took is logged at info."""
    with caplog.at_level(logging.INFO, logger="orchestrator"):
        async with main.lifespan(main.app):
            await _startup_finished()
    assert anchoring.pinned == ["pinned:tag"]
    assert len(anchoring.requests) == len(ANCHOR_TOKENS)
    for request in anchoring.requests:
        _assert_anchor(request, "pinned:tag")
    # Two distinct tokens: the second departs from the first exactly at the boundary,
    # which is what makes the runner keep a snapshot there on an empty cache.
    assert [r.messages[-1].content for r in anchoring.requests] == list(ANCHOR_TOKENS)
    assert all(seen >= 1 for seen in anchoring.leases_seen)
    assert model_usage.in_use("pinned:tag") == 0
    assert any(
        "anchored the prompt cache" in r.getMessage() and r.levelno == logging.INFO
        for r in caplog.records
    )


async def test_a_failed_anchor_is_logged_and_does_not_fail_startup(
    anchoring: AnchoringClient, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    anchoring.stream_error = RuntimeError("engine fell over")
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            await _startup_finished()
            assert (await client.get("/health")).status_code == 200
    assert models_rest.pin_status() is not None
    assert models_rest.pin_status().state == "loaded"  # type: ignore[union-attr]
    assert any(
        "could not anchor the prompt cache" in r.getMessage() and r.levelno == logging.WARNING
        for r in caplog.records
    )
    assert model_usage.in_use("pinned:tag") == 0


async def test_shutdown_cancels_an_anchor_still_running(anchoring: AnchoringClient) -> None:
    anchoring.gate = asyncio.Event()
    async with main.lifespan(main.app):
        while not anchoring.requests:
            await asyncio.sleep(0)
    assert anchoring.cancelled.is_set()
    assert main._startup_pin_task is not None and main._startup_pin_task.done()
    assert model_usage.in_use("pinned:tag") == 0


async def test_a_switch_during_the_startup_anchor_cancels_it(
    anchoring: AnchoringClient, client: httpx.AsyncClient
) -> None:
    """The startup anchor runs in the same registry as a switch's, so a switch away
    cancels it and the outgoing model's lease is let go."""
    anchoring.gate = asyncio.Event()
    async with main.lifespan(main.app):
        while not anchoring.requests:
            await asyncio.sleep(0)
        assert anchoring.requests[0].model == "pinned:tag"
        response = await client.post("/v1/models/active", json={"model": "gemma4:31b"})
        assert response.status_code == 200
        await asyncio.wait_for(anchoring.cancelled.wait(), 5.0)
        anchoring.gate.set()
        await models_rest.wait_for_pending_anchors()
        await models_rest.wait_for_pending_releases()
        assert model_usage.in_use("pinned:tag") == 0
        assert [r.model for r in anchoring.requests[1:]] == ["gemma4:31b"] * len(ANCHOR_TOKENS)


async def test_a_switch_during_the_startup_pin_skips_the_old_models_anchor(
    anchoring: AnchoringClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The anchor runs only for the model still in use when it would start."""
    pin = anchoring.pin

    async def pin_then_switch(model: str) -> None:
        await pin(model)
        monkeypatch.setattr(main, "selected_model", lambda: "another:tag")

    anchoring.pin = pin_then_switch  # type: ignore[method-assign]
    async with main.lifespan(main.app):
        await _startup_finished()
    assert anchoring.pinned == ["pinned:tag"]
    assert anchoring.requests == []


async def test_a_hung_anchor_times_out_and_releases_the_lease(
    anchoring: AnchoringClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A backend that never answers cannot hold the model's lease past the bound."""
    monkeypatch.setattr(main, "_ANCHOR_TIMEOUT_S", 0.05)
    anchoring.gate = asyncio.Event()
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            await _startup_finished()
            assert anchoring.cancelled.is_set()
            assert model_usage.in_use("pinned:tag") == 0
    assert any("did not finish within" in r.getMessage() for r in caplog.records)


async def test_an_anchor_skipped_while_locked_runs_after_unlock(
    anchoring: AnchoringClient, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store that is locked at boot cannot be read for the anchor's context, so the
    anchor waits for ``POST /v1/unlock`` and then runs."""
    monkeypatch.setattr(panic, "_locked", True)
    async with main.lifespan(main.app):
        await _startup_finished()
        assert anchoring.requests == []
        response = await client.post("/v1/unlock", json={})
        assert response.status_code == 200
        await models_rest.wait_for_pending_anchors()
        assert [r.model for r in anchoring.requests] == ["pinned:tag"] * len(ANCHOR_TOKENS)
        # Once it ran, a later unlock does not anchor again.
        await client.post("/v1/unlock", json={})
        await models_rest.wait_for_pending_anchors()
        assert len(anchoring.requests) == len(ANCHOR_TOKENS)


async def test_a_failed_pin_sends_no_anchor(anchoring: AnchoringClient) -> None:
    async def refuse(model: str) -> None:
        raise RuntimeError("not pulled")

    anchoring.pin = refuse  # type: ignore[method-assign]
    async with main.lifespan(main.app):
        await _startup_finished()
    assert anchoring.requests == []


async def test_a_switch_anchors_the_new_model(
    anchoring: AnchoringClient, client: httpx.AsyncClient
) -> None:
    """After ``POST /v1/models/active`` pins a new model, the anchor goes to that model."""
    response = await client.post("/v1/models/active", json={"model": "gemma4:31b"})
    assert response.status_code == 200
    await models_rest.wait_for_pending_anchors()
    await models_rest.wait_for_pending_releases()
    assert len(anchoring.requests) == len(ANCHOR_TOKENS)
    for request in anchoring.requests:
        _assert_anchor(request, "gemma4:31b")
    assert all(seen >= 1 for seen in anchoring.leases_seen)
    assert model_usage.in_use("gemma4:31b") == 0


async def test_shutdown_cancels_a_switch_anchor(
    anchoring: AnchoringClient, client: httpx.AsyncClient
) -> None:
    anchoring.gate = asyncio.Event()
    response = await client.post("/v1/models/active", json={"model": "gemma4:31b"})
    assert response.status_code == 200
    while not anchoring.requests:
        await asyncio.sleep(0)
    await models_rest.cancel_pending_anchors()
    assert anchoring.cancelled.is_set()
    assert model_usage.in_use("gemma4:31b") == 0
    await models_rest.wait_for_pending_releases()


async def test_the_anchor_matches_a_real_turns_system_message(
    client: httpx.AsyncClient,
) -> None:
    """The anchor is only useful if a real turn shares its prefix: the system message a
    turn in the default project sends, in either mode, is the anchor's system message."""
    scripted = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text="ok"))
    main.app.dependency_overrides[main.get_model_client] = lambda: scripted
    for voice in ("0", "1"):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
            headers={"X-Sotto-Voice": voice},
        )
        assert response.status_code == 200
    model = main.selected_model()
    system, _tools = _DEFAULT_ASSEMBLER.build_system(main._anchor_context(), model=model)
    turns = [call for call in scripted.calls if not is_title_request(call)]
    assert [call.messages[0].content for call in turns] == [system.content] * 2
