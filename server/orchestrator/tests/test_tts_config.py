# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for TTS service configuration loading."""

from __future__ import annotations

import pytest

from orchestrator.config import (
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_URL,
    DEFAULT_TTS_VOICE,
    load_tts_config,
)


def test_defaults_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env vars set, the documented placeholder defaults are used."""
    monkeypatch.delenv("SOTTO_TTS_URL", raising=False)
    monkeypatch.delenv("SOTTO_TTS_MODEL", raising=False)
    monkeypatch.delenv("SOTTO_TTS_VOICE", raising=False)

    config = load_tts_config()

    assert config.base_url == DEFAULT_TTS_URL
    assert config.model == DEFAULT_TTS_MODEL
    assert config.voice == DEFAULT_TTS_VOICE


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Kokoro-FastAPI URL, model tag, and default voice are a config change."""
    monkeypatch.setenv("SOTTO_TTS_URL", "http://127.0.0.1:9880")
    monkeypatch.setenv("SOTTO_TTS_MODEL", "kokoro-v1")
    monkeypatch.setenv("SOTTO_TTS_VOICE", "am_michael")

    config = load_tts_config()

    assert config.base_url == "http://127.0.0.1:9880"
    assert config.model == "kokoro-v1"
    assert config.voice == "am_michael"
