# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for model configuration loading."""

from __future__ import annotations

import pytest

from orchestrator.config import (
    DEFAULT_MODEL_TAG,
    DEFAULT_OLLAMA_HOST,
    DEFAULT_ORCH_HOST,
    DEFAULT_ORCH_PORT,
    load_model_config,
    load_server_config,
)


def test_defaults_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env vars set, the documented placeholder defaults are used."""
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("SOTTO_MODEL_TAG", raising=False)
    monkeypatch.delenv("SOTTO_OLLAMA_API_KEY", raising=False)

    config = load_model_config()

    assert config.base_url == DEFAULT_OLLAMA_HOST
    assert config.model == DEFAULT_MODEL_TAG
    assert config.api_key == ""


def test_ollama_api_key_loaded_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SOTTO_OLLAMA_API_KEY is read so an authenticated gateway can be configured."""
    monkeypatch.setenv("SOTTO_OLLAMA_API_KEY", "oa-key")

    assert load_model_config().api_key == "oa-key"


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Environment variables override the defaults so tags are a config change."""
    monkeypatch.setenv("OLLAMA_HOST", "http://host.docker.internal:11434")
    monkeypatch.setenv("SOTTO_MODEL_TAG", "gemma4:31b")

    config = load_model_config()

    assert config.base_url == "http://host.docker.internal:11434"
    assert config.model == "gemma4:31b"


def test_server_bind_defaults_to_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env set, the orchestrator binds loopback per the safe native posture.

    config-and-secrets.md section 4.5 pins ``SOTTO_ORCH_HOST`` to ``127.0.0.1`` and
    forbids a public bind in the native default. The default must never be
    ``0.0.0.0``.
    """
    monkeypatch.delenv("SOTTO_ORCH_HOST", raising=False)
    monkeypatch.delenv("SOTTO_ORCH_PORT", raising=False)

    config = load_server_config()

    assert config.host == DEFAULT_ORCH_HOST == "127.0.0.1"
    assert config.host != "0.0.0.0"
    assert config.port == DEFAULT_ORCH_PORT == 8000


def test_server_bind_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Containers override the bind to ``0.0.0.0`` through the environment."""
    monkeypatch.setenv("SOTTO_ORCH_HOST", "0.0.0.0")
    monkeypatch.setenv("SOTTO_ORCH_PORT", "9001")

    config = load_server_config()

    assert config.host == "0.0.0.0"
    assert config.port == 9001
