# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the E4B edge tier and the edge-to-fast switchover.

The orchestrator carries the ``edge`` tier only as a shared vocabulary with the
phone: the on-device E4B model is the app's offline safety net when the iroh link
is down, so the server never serves ``edge`` live. These tests pin that contract,
per docs/specs/agent-loop.md section 5. They drive the loop with the deterministic
``ScriptedModelClient`` so no GPU, network, or real E4B model is needed.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from orchestrator.agent import run_agent_turn, run_agent_turn_buffered
from orchestrator.config import DEFAULT_EDGE_TAG, load_router_config
from orchestrator.model.router import ModelRouter
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    AssistantTextDelta,
    ModelMessage,
    ToolSpec,
    TurnCompleted,
    TurnContext,
)

FAST_TAG = "tag-fast"
QUALITY_TAG = "tag-quality"
EDGE_TAG = "tag-edge"


def _router(**kwargs: object) -> ModelRouter:
    """Build a router with distinct per-tier tags so routing is observable."""
    tags = {"fast": FAST_TAG, "quality": QUALITY_TAG, "edge": EDGE_TAG}
    return ModelRouter(tags, **kwargs)  # type: ignore[arg-type]


def _ctx(**overrides: object) -> TurnContext:
    """Build a TurnContext with benign defaults, overriding named fields."""
    base: dict[str, object] = {
        "chat_id": "chat-1",
        "project_id": None,
        "history": [ModelMessage(role="user", content="hello there")],
        "enabled_tools": [],
        "disabled_tools": [],
    }
    base.update(overrides)
    return TurnContext(**base)  # type: ignore[arg-type]


def _tool(name: str, risk: str = "low") -> ToolSpec:
    return ToolSpec(name=name, description="x", parameters={}, executor="server", risk=risk)  # type: ignore[arg-type]


# --- AC1: edge tier is in the tag table, loaded from config ------------------


def test_router_resolves_edge_to_the_configured_tag() -> None:
    """resolve returns the injected edge tag, never a hardcoded literal."""
    assert _router().resolve("edge") == EDGE_TAG


def test_config_loads_the_edge_placeholder_tag() -> None:
    """load_router_config carries the placeholder edge tag with no env set."""
    assert load_router_config().tags["edge"] == DEFAULT_EDGE_TAG


def test_config_edge_tag_overridable_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SOTTO_MODEL_EDGE overrides the edge placeholder, so it stays a config change."""
    monkeypatch.setenv("SOTTO_MODEL_EDGE", "edge-from-env")
    assert load_router_config().tags["edge"] == "edge-from-env"


def test_loop_and_router_have_no_hardcoded_model_tag() -> None:
    """The loop and the router must not embed a concrete tag; tags are injected."""
    src = Path(__file__).resolve().parents[1] / "src" / "orchestrator"
    for module in ("agent.py", "model/router.py"):
        assert "gemma" not in (src / module).read_text().lower()


# --- AC2: choose never live-routes edge -------------------------------------


def test_choose_never_returns_edge_across_contexts() -> None:
    """choose only ever yields a served tier, including for edge overrides."""
    router = _router()
    contexts = (
        _ctx(),
        _ctx(tier_override="edge"),
        _ctx(enabled_tools=[_tool("wipe", risk="high")]),
        _ctx(history=[ModelMessage(role="user", content="x" * 10_000)]),
    )
    for ctx in contexts:
        assert router.choose(ctx) in ("fast", "quality")


# --- AC3: an edge override is switched over to fast inside the turn ----------


async def test_edge_override_switches_over_to_the_fast_tag() -> None:
    """run_agent_turn serves an edge override from the configured fast tag."""
    client = ScriptedModelClient([ScriptedStep(text="hi", finish_reason="stop")])
    ctx = _ctx(tier_override="edge")

    async for _ in run_agent_turn(ctx, client=client, router=_router()):
        pass

    assert client.calls[0].model == FAST_TAG


# --- AC4: the switchover warns exactly once, and only on edge ----------------


async def test_edge_switchover_emits_exactly_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The edge-to-fast switchover logs exactly one WARNING naming the edge tier."""
    client = ScriptedModelClient([ScriptedStep(text="hi", finish_reason="stop")])
    ctx = _ctx(tier_override="edge")

    with caplog.at_level(logging.WARNING):
        await run_agent_turn_buffered(ctx, client=client, router=_router())

    warnings = [
        r for r in caplog.records if r.levelno == logging.WARNING and "edge" in r.getMessage()
    ]
    assert len(warnings) == 1


async def test_non_edge_turn_emits_no_switchover_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A non-edge request produces no edge-switchover warning."""
    client = ScriptedModelClient([ScriptedStep(text="hi", finish_reason="stop")])
    ctx = _ctx()

    with caplog.at_level(logging.WARNING):
        await run_agent_turn_buffered(ctx, client=client, router=_router())

    assert not [
        r for r in caplog.records if r.levelno == logging.WARNING and "edge" in r.getMessage()
    ]


# --- AC5: the turn completes normally after switchover ----------------------


async def test_turn_completes_normally_after_switchover() -> None:
    """After the edge switchover the turn streams text and completes once with stop."""
    text = "Three items are left: copy review, the pricing page, and final QA."
    client = ScriptedModelClient([ScriptedStep(text=text, chunk_size=4, finish_reason="stop")])
    ctx = _ctx(tier_override="edge")

    deltas: list[str] = []
    completions: list[TurnCompleted] = []
    async for event in run_agent_turn(ctx, client=client, router=_router()):
        if isinstance(event, AssistantTextDelta):
            deltas.append(event.text)
        elif isinstance(event, TurnCompleted):
            completions.append(event)

    assert "".join(deltas) == text
    assert len(completions) == 1
    assert completions[0].finish_reason == "stop"
