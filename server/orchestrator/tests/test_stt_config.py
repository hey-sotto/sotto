# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for STT service configuration loading."""

from __future__ import annotations

import pytest

from orchestrator.config import (
    DEFAULT_STT_FALLBACK_MODEL,
    DEFAULT_STT_MODEL,
    DEFAULT_STT_URL,
    load_stt_config,
)


def test_defaults_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env vars set, the documented placeholder defaults are used."""
    monkeypatch.delenv("SOTTO_STT_URL", raising=False)
    monkeypatch.delenv("SOTTO_STT_MODEL", raising=False)
    monkeypatch.delenv("SOTTO_STT_FALLBACK_URL", raising=False)
    monkeypatch.delenv("SOTTO_STT_FALLBACK_MODEL", raising=False)

    config = load_stt_config()

    assert config.base_url == DEFAULT_STT_URL
    assert config.model == DEFAULT_STT_MODEL
    # The switchover is opt-in: no fallback URL means a single primary recognizer.
    assert config.fallback_url == ""
    assert config.has_fallback is False


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Parakeet server URL and model tag are a config change, not a code edit."""
    monkeypatch.setenv("SOTTO_STT_URL", "http://127.0.0.1:9000")
    monkeypatch.setenv("SOTTO_STT_MODEL", "parakeet-tdt-0.6b-v3")

    config = load_stt_config()

    assert config.base_url == "http://127.0.0.1:9000"
    assert config.model == "parakeet-tdt-0.6b-v3"


def test_fallback_env_enables_switchover(monkeypatch: pytest.MonkeyPatch) -> None:
    """Setting a fallback URL arms the whisper.cpp switchover (audio.md section 5)."""
    monkeypatch.setenv("SOTTO_STT_FALLBACK_URL", "http://127.0.0.1:8001")
    monkeypatch.setenv("SOTTO_STT_FALLBACK_MODEL", "whisper-large-v3")

    config = load_stt_config()

    assert config.fallback_url == "http://127.0.0.1:8001"
    assert config.fallback_model == "whisper-large-v3"
    assert config.has_fallback is True


def test_fallback_model_defaults_when_only_url_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fallback URL with no model tag falls back to the documented placeholder."""
    monkeypatch.setenv("SOTTO_STT_FALLBACK_URL", "http://127.0.0.1:8001")
    monkeypatch.delenv("SOTTO_STT_FALLBACK_MODEL", raising=False)

    config = load_stt_config()

    assert config.has_fallback is True
    assert config.fallback_model == DEFAULT_STT_FALLBACK_MODEL


def test_default_model_is_the_recognizer_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default tag is the recognizer's documented model, not the retired v3 name."""
    monkeypatch.delenv("SOTTO_STT_MODEL", raising=False)

    assert DEFAULT_STT_MODEL == "parakeet-tdt-0.6b-v2"
    assert load_stt_config().model == "parakeet-tdt-0.6b-v2"


def test_host_variable_from_compose_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The compose files set SOTTO_STT_HOST; the loader accepts it as the base URL."""
    monkeypatch.delenv("SOTTO_STT_URL", raising=False)
    monkeypatch.setenv("SOTTO_STT_HOST", "http://stt:8001")

    assert load_stt_config().base_url == "http://stt:8001"


def test_url_wins_over_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """SOTTO_STT_URL is the primary name; HOST is only the compose-file alias."""
    monkeypatch.setenv("SOTTO_STT_URL", "http://127.0.0.1:9000")
    monkeypatch.setenv("SOTTO_STT_HOST", "http://stt:8001")

    assert load_stt_config().base_url == "http://127.0.0.1:9000"


def test_streaming_uplink_is_on_by_default_and_can_be_turned_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A whisper.cpp primary takes multipart only, so a stack can switch streaming off."""
    monkeypatch.delenv("SOTTO_STT_STREAM", raising=False)
    assert load_stt_config().stream is True

    monkeypatch.setenv("SOTTO_STT_STREAM", "0")
    assert load_stt_config().stream is False
