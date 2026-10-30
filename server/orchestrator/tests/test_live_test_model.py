# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for picking the model the live GPU suite runs on.

The GPU suite runs against the production Ollama on the mini, where every loaded
model stays resident. Picking a model that is not already loaded leaves a second
large model in memory beside the one Sotto serves, so the pick prefers what is
resident and falls back to the recommended model, never a hardcoded tag.
"""

from __future__ import annotations

from orchestrator.model.testing import live_test_model

_RECOMMENDED = "gemma4:31b-mlx"
_INSTALLED = [
    {"name": "gemma4:31b-mlx", "capabilities": ["completion", "tools"]},
    {"name": "gemma4:26b-mlx", "capabilities": ["completion", "tools"]},
    {"name": "bge-m3:latest", "capabilities": ["embedding"]},
]


def test_a_configured_model_wins() -> None:
    """An explicit SOTTO_MODEL is used as given."""
    picked = live_test_model("gemma4:e4b", [{"name": "gemma4:31b-mlx"}], _INSTALLED, _RECOMMENDED)
    assert picked == "gemma4:e4b"


def test_the_hermetic_stand_in_counts_as_unset() -> None:
    """The conftest placeholder is not a real model, so the live pick applies."""
    picked = live_test_model(
        "sotto-test-model:latest", [{"name": "gemma4:26b-mlx"}], _INSTALLED, _RECOMMENDED
    )
    assert picked == "gemma4:26b-mlx"


def test_the_resident_chat_model_is_reused() -> None:
    """With nothing configured, the chat model already loaded is used, not a new one."""
    resident = [{"name": "bge-m3:latest"}, {"name": "gemma4:26b-mlx"}]
    assert live_test_model("", resident, _INSTALLED, _RECOMMENDED) == "gemma4:26b-mlx"


def test_the_recommended_model_is_preferred_among_resident_ones() -> None:
    """When several chat models are loaded, the recommended one is picked."""
    resident = [{"name": "gemma4:26b-mlx"}, {"name": "gemma4:31b-mlx"}]
    assert live_test_model("", resident, _INSTALLED, _RECOMMENDED) == _RECOMMENDED


def test_nothing_resident_falls_back_to_the_recommended_model() -> None:
    """With only the embedder loaded, the recommended model is the pick."""
    resident = [{"name": "bge-m3:latest"}]
    assert live_test_model("", resident, _INSTALLED, _RECOMMENDED) == _RECOMMENDED
