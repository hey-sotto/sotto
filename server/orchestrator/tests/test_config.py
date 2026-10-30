# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for model configuration loading."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from orchestrator.config import (
    DEFAULT_OLLAMA_HOST,
    DEFAULT_ORCH_HOST,
    DEFAULT_ORCH_PORT,
    configure_logging,
    load_log_level,
    load_model_config,
    load_model_prefs_path,
    load_server_config,
    removed_model_env_vars,
    warn_removed_model_env_vars,
)
from orchestrator.db import _default_db_path, default_data_dir


def test_defaults_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env vars set, the documented placeholder defaults are used."""
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("SOTTO_MODEL", raising=False)
    monkeypatch.delenv("SOTTO_OLLAMA_API_KEY", raising=False)

    config = load_model_config()

    assert config.base_url == DEFAULT_OLLAMA_HOST
    assert config.model is None
    assert config.api_key == ""


def test_ollama_api_key_loaded_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SOTTO_OLLAMA_API_KEY is read so an authenticated gateway can be configured."""
    monkeypatch.setenv("SOTTO_OLLAMA_API_KEY", "oa-key")

    assert load_model_config().api_key == "oa-key"


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Environment variables override the defaults so tags are a config change."""
    monkeypatch.setenv("OLLAMA_HOST", "http://host.docker.internal:11434")
    config = load_model_config()

    assert config.base_url == "http://host.docker.internal:11434"


def test_load_model_config_reads_sotto_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """SOTTO_MODEL names the model the server runs when nothing is picked in an app."""
    monkeypatch.setenv("SOTTO_MODEL", "gemma4:31b-mlx")
    assert load_model_config().model == "gemma4:31b-mlx"


def test_blank_sotto_model_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blank SOTTO_MODEL is the same as an unset one."""
    monkeypatch.setenv("SOTTO_MODEL", "  ")
    assert load_model_config().model is None


def test_removed_model_env_vars_lists_only_set_ones() -> None:
    """Only the removed variables that are set, in the documented order, are listed."""
    environ = {"SOTTO_MODEL_QUALITY": "x", "SOTTO_MODEL_FAST": "y", "SOTTO_MODEL": "z"}
    assert removed_model_env_vars(environ) == ["SOTTO_MODEL_FAST", "SOTTO_MODEL_QUALITY"]


def test_warn_removed_model_env_vars_logs_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every removed variable that is set is named in a single warning."""
    warn_removed_model_env_vars({"SOTTO_MODEL_FAST": "a", "SOTTO_ROUTER_TOKEN_BUDGET": "9"})
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "SOTTO_MODEL_FAST, SOTTO_ROUTER_TOKEN_BUDGET" in warnings[0].getMessage()


def test_no_warning_when_nothing_removed_is_set(caplog: pytest.LogCaptureFixture) -> None:
    """A clean environment logs nothing."""
    warn_removed_model_env_vars({"SOTTO_MODEL": "a"})
    assert not caplog.records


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


def test_model_prefs_default_is_absolute_and_ignores_the_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # launchd starts the orchestrator in "/", where a cwd-relative data/ cannot be made.
    monkeypatch.delenv("SOTTO_MODEL_PREFS_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    path = load_model_prefs_path()
    assert path.is_absolute()
    assert path == default_data_dir() / "model_prefs.json"
    assert not path.is_relative_to(tmp_path)


def test_model_prefs_default_sits_beside_the_default_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SOTTO_MODEL_PREFS_FILE", raising=False)
    assert load_model_prefs_path().parent == _default_db_path().parent


def test_model_prefs_env_override_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "prefs.json"
    monkeypatch.setenv("SOTTO_MODEL_PREFS_FILE", str(target))
    assert load_model_prefs_path() == target


@pytest.mark.parametrize(
    ("raw", "level"),
    [
        (None, logging.INFO),
        ("info", logging.INFO),
        ("TRACE", logging.DEBUG),
        ("debug", logging.DEBUG),
        ("warn", logging.WARNING),
        (" error ", logging.ERROR),
        ("loud", logging.INFO),
    ],
)
def test_log_level_maps_the_documented_spellings(raw: str | None, level: int) -> None:
    """SOTTO_LOG_LEVEL maps onto Python levels, `trace` collapsing to debug."""
    environ = {} if raw is None else {"SOTTO_LOG_LEVEL": raw}
    assert load_log_level(environ) == level


def test_configure_logging_installs_one_handler_at_the_level() -> None:
    """The service entry point gets one stderr handler, even when called twice."""
    package_logger = logging.getLogger("orchestrator")
    before_handlers, before_level = list(package_logger.handlers), package_logger.level
    try:
        configure_logging({"SOTTO_LOG_LEVEL": "debug"})
        configure_logging({"SOTTO_LOG_LEVEL": "warn"})
        added = [h for h in package_logger.handlers if h not in before_handlers]
        assert len(added) == 1
        assert package_logger.level == logging.WARNING
    finally:
        for handler in list(package_logger.handlers):
            if handler not in before_handlers:
                package_logger.removeHandler(handler)
        package_logger.setLevel(before_level)
