# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the ModelRouter tier-routing policy.

These exercise the deterministic routing logic over plain dataclasses with no
GPU and no network, per docs/specs/agent-loop.md section 5 and docs/specs/api.md
section 6. Tags are injected, never hardcoded, and an unset tag is a loud
startup error rather than a silent substitution.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from orchestrator.model.router import (
    MissingModelTagError,
    ModelRouter,
    UnknownModelAliasError,
)
from orchestrator.model.types import ModelMessage, ToolSpec, TurnContext


def _ctx(**overrides: object) -> TurnContext:
    """Build a TurnContext with benign defaults, overriding named fields."""
    base: dict[str, object] = {
        "chat_id": "chat-1",
        "project_id": None,
        "history": [ModelMessage(role="user", content="hi")],
        "enabled_tools": [],
        "disabled_tools": [],
    }
    base.update(overrides)
    return TurnContext(**base)  # type: ignore[arg-type]


def _tool(name: str, risk: str = "low") -> ToolSpec:
    return ToolSpec(name=name, description="x", parameters={}, executor="server", risk=risk)  # type: ignore[arg-type]


def _router(**kwargs: object) -> ModelRouter:
    tags = {"fast": "tag-fast", "quality": "tag-quality"}
    return ModelRouter(tags, **kwargs)  # type: ignore[arg-type]


# --- resolve and the unset-tag startup error (criterion 2) -------------------


def test_resolve_returns_injected_tags() -> None:
    """resolve maps a tier to the tag loaded into the tags dict, never a literal."""
    router = ModelRouter({"fast": "alpha:fast", "quality": "beta:quality"})
    assert router.resolve("fast") == "alpha:fast"
    assert router.resolve("quality") == "beta:quality"


def test_resolve_reads_env_loaded_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tags dict is loaded from SOTTO_MODEL_FAST / SOTTO_MODEL_QUALITY."""
    from orchestrator.config import load_router_config

    monkeypatch.setenv("SOTTO_MODEL_FAST", "fast-from-env")
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "quality-from-env")
    router = ModelRouter(load_router_config().tags)
    assert router.resolve("fast") == "fast-from-env"
    assert router.resolve("quality") == "quality-from-env"


@pytest.mark.parametrize(
    ("missing", "variable"),
    [("fast", "SOTTO_MODEL_FAST"), ("quality", "SOTTO_MODEL_QUALITY")],
)
def test_unset_tag_is_a_startup_error(missing: str, variable: str) -> None:
    """An empty tag raises a clear error naming the missing variable, no fallback."""
    tags = {"fast": "tag-fast", "quality": "tag-quality"}
    tags[missing] = ""
    with pytest.raises(MissingModelTagError) as excinfo:
        ModelRouter(tags)
    assert variable in str(excinfo.value)


def test_missing_tag_key_is_a_startup_error() -> None:
    """A wholly absent tier key raises, never a silent substitution."""
    with pytest.raises(MissingModelTagError) as excinfo:
        ModelRouter({"fast": "tag-fast"})
    assert "SOTTO_MODEL_QUALITY" in str(excinfo.value)


# --- choose first-match policy (criterion 3) ---------------------------------


def test_choose_honors_tier_override() -> None:
    """An explicit override wins over every heuristic."""
    router = _router()
    assert router.choose(_ctx(tier_override="quality")) == "quality"
    # Override to fast even though a high-risk tool would otherwise escalate.
    ctx = _ctx(tier_override="fast", enabled_tools=[_tool("wipe", risk="high")])
    assert router.choose(ctx) == "fast"


def test_choose_escalates_on_high_risk_tool() -> None:
    """A single enabled high-risk tool routes quality."""
    router = _router()
    ctx = _ctx(enabled_tools=[_tool("read", risk="low"), _tool("wipe", risk="high")])
    assert router.choose(ctx) == "quality"


def test_choose_escalates_when_prompt_exceeds_token_budget() -> None:
    """A prompt over the configured token budget routes quality."""
    router = _router(token_budget=10)
    long_text = "word " * 200
    ctx = _ctx(history=[ModelMessage(role="user", content=long_text)])
    assert router.choose(ctx) == "quality"


def test_choose_escalates_on_hard_task_keyword() -> None:
    """A hard-task keyword in the latest user message routes quality."""
    router = _router(hard_task_keywords=("step by step",), hard_task_min_chars=10_000)
    ctx = _ctx(history=[ModelMessage(role="user", content="walk me step by step")])
    assert router.choose(ctx) == "quality"


def test_choose_escalates_on_hard_task_length() -> None:
    """A long latest user message routes quality on the length heuristic alone."""
    router = _router(hard_task_min_chars=20, hard_task_keywords=())
    ctx = _ctx(history=[ModelMessage(role="user", content="x" * 50)])
    assert router.choose(ctx) == "quality"


def test_choose_defaults_to_fast() -> None:
    """With no trigger, the everyday tier is fast."""
    router = _router(token_budget=10_000, hard_task_min_chars=10_000, hard_task_keywords=())
    ctx = _ctx(history=[ModelMessage(role="user", content="hello there")])
    assert router.choose(ctx) == "fast"


# --- edge is never live-routed (criterion 4) ---------------------------------


def test_choose_never_returns_edge() -> None:
    """choose yields only fast or quality across the heuristic branches."""
    router = _router()
    for ctx in (
        _ctx(),
        _ctx(enabled_tools=[_tool("wipe", risk="high")]),
        _ctx(tier_override="quality"),
    ):
        assert router.choose(ctx) in ("fast", "quality")


def test_edge_override_downgrades_to_fast_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An edge override is downgraded to fast and logs a warning, never served."""
    router = _router()
    with caplog.at_level(logging.WARNING):
        assert router.choose(_ctx(tier_override="edge")) == "fast"
    assert any(record.levelno == logging.WARNING for record in caplog.records)
    assert any("edge" in record.getMessage() for record in caplog.records)


# --- OpenAI alias mapping (criterion 5) --------------------------------------


def test_alias_fast_and_quality_round_trip() -> None:
    """sotto-fast and sotto-quality resolve to their tier and echo themselves."""
    router = _router()
    fast = router.resolve_alias("sotto-fast", _ctx())
    assert (fast.tier, fast.alias, fast.tag) == ("fast", "sotto-fast", "tag-fast")
    quality = router.resolve_alias("sotto-quality", _ctx())
    assert (quality.tier, quality.alias, quality.tag) == ("quality", "sotto-quality", "tag-quality")


def test_alias_auto_reports_the_chosen_tier() -> None:
    """sotto-auto runs choose and echoes the concrete alias actually used."""
    router = _router()
    fast_ctx = _ctx()
    auto_fast = router.resolve_alias("sotto-auto", fast_ctx)
    assert auto_fast.tier == "fast"
    assert auto_fast.alias == "sotto-fast"

    quality_ctx = _ctx(enabled_tools=[_tool("wipe", risk="high")])
    auto_quality = router.resolve_alias("sotto-auto", quality_ctx)
    assert auto_quality.tier == "quality"
    assert auto_quality.alias == "sotto-quality"


def test_alias_local_downgrades_to_fast_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """sotto-local reaching the Mac is served from fast and reports sotto-fast."""
    router = _router()
    with caplog.at_level(logging.WARNING):
        local = router.resolve_alias("sotto-local", _ctx())
    assert (local.tier, local.alias, local.tag) == ("fast", "sotto-fast", "tag-fast")
    assert any(record.levelno == logging.WARNING for record in caplog.records)


def test_unknown_alias_raises() -> None:
    """An alias matching no tier raises so the HTTP layer can return 404."""
    router = _router()
    with pytest.raises(UnknownModelAliasError):
        router.resolve_alias("gpt-4o", _ctx())


# --- no hardcoded backend tags in the router (criterion 1) -------------------


def test_router_source_has_no_literal_model_tag() -> None:
    """router.py must not embed a concrete model tag; tags are injected."""
    source = Path(__file__).resolve().parents[1] / "src" / "orchestrator" / "model" / "router.py"
    assert "gemma" not in source.read_text().lower()


# --- main.py wiring (criterion 1: tags read from config in main wiring) -------


def test_create_router_reads_tags_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The main.py builder injects the env-loaded tags into the router."""
    from orchestrator.main import create_router

    monkeypatch.setenv("SOTTO_MODEL_FAST", "wired-fast")
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "wired-quality")
    router = create_router()
    assert router.resolve("fast") == "wired-fast"
    assert router.resolve("quality") == "wired-quality"


def test_create_router_raises_on_unset_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Startup wiring fails loudly when a served tier's tag is unset."""
    from orchestrator.main import create_router

    monkeypatch.delenv("SOTTO_MODEL_FAST", raising=False)
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "wired-quality")
    with pytest.raises(MissingModelTagError) as excinfo:
        create_router()
    assert "SOTTO_MODEL_FAST" in str(excinfo.value)


# --- single active-model override (issue #226) -------------------------------


def test_set_active_overrides_every_tier() -> None:
    """A pinned active model wins for every tier over the per-tier tags."""
    router = _router()
    router.set_active("pinned:model")
    assert router.resolve("fast") == "pinned:model"
    assert router.resolve("quality") == "pinned:model"
    assert router.active == "pinned:model"


def test_set_active_none_restores_tier_routing() -> None:
    """Clearing the active model restores normal per-tier resolution."""
    router = _router()
    router.set_active("pinned:model")
    router.set_active(None)
    assert router.active is None
    assert router.resolve("fast") == "tag-fast"
    assert router.resolve("quality") == "tag-quality"


def test_set_active_empty_string_clears_override() -> None:
    """An empty string is treated as clearing the override, never a real tag."""
    router = _router()
    router.set_active("pinned:model")
    router.set_active("")
    assert router.active is None
    assert router.resolve("fast") == "tag-fast"


def test_active_overrides_even_an_unset_tier_tag() -> None:
    """With an active model set, resolve never consults the (possibly unset) tags."""
    tags = {"fast": "tag-fast", "quality": "tag-quality"}
    router = ModelRouter(tags)
    router.set_active("pinned:model")
    # A tier that would normally resolve fine still returns the active model.
    assert router.resolve("quality") == "pinned:model"


def test_choose_still_runs_under_an_active_model() -> None:
    """choose is independent of the tag override, so the echoed alias stays honest."""
    router = _router()
    router.set_active("pinned:model")
    ctx = _ctx(history=[ModelMessage(role="user", content="hi")])
    # A short benign turn still routes to fast; the served tag is the active model.
    assert router.choose(ctx) == "fast"
    resolution = router.resolve_alias("sotto-auto", ctx)
    assert resolution.alias == "sotto-fast"
    assert resolution.tag == "pinned:model"
