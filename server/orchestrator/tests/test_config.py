"""Tests for the typed configuration layer.

These verify the contract in docs/specs/config-and-secrets.md: zero-config
defaults boot a native, local-only posture (SQLite store, loopback binds), env
overrides take precedence over those defaults, and secret-bearing values are
redacted from any log-facing summary.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from orchestrator.config import Settings

# Every environment variable the orchestrator settings object reads. Cleared
# before each test so defaults are observed without host-environment bleed.
_MANAGED_ENV = [
    "OLLAMA_HOST",
    "DATABASE_URL",
    "SOTTO_MODEL_FAST",
    "SOTTO_MODEL_QUALITY",
    "SOTTO_EMBED_MODEL",
    "SOTTO_STT_HOST",
    "SOTTO_STT_MODEL",
    "SOTTO_TTS_HOST",
    "SOTTO_TTS_VOICE",
    "SOTTO_ORCH_HOST",
    "SOTTO_ORCH_PORT",
    "SOTTO_SIDECAR_SOCKET",
    "SOTTO_LOG_LEVEL",
]


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every managed variable so defaults are exercised in isolation."""
    for name in _MANAGED_ENV:
        monkeypatch.delenv(name, raising=False)


def test_defaults_boot_native_local_posture(clean_env: None) -> None:
    """With an empty environment the settings boot the native local-only posture.

    SQLite store, loopback orchestrator bind, and the default log level, matching
    section 11 ("Defaults at a glance") of the config-and-secrets spec.
    """
    settings = Settings(_env_file=None)

    assert settings.database_url == "sqlite+aiosqlite:///./data/sotto.db"
    assert settings.orch_host == "127.0.0.1"
    assert settings.orch_port == 8000
    assert settings.ollama_host == "http://127.0.0.1:11434"
    assert settings.tts_host == "http://127.0.0.1:8880"
    assert settings.log_level == "info"


def test_env_overrides_take_effect(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real environment variable overrides the documented default.

    Covers both the unprefixed ecosystem names (OLLAMA_HOST, DATABASE_URL) and
    the SOTTO_-prefixed names.
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://sotto:pw@db:5432/sotto")
    monkeypatch.setenv("OLLAMA_HOST", "http://ollama:11434")
    monkeypatch.setenv("SOTTO_ORCH_HOST", "0.0.0.0")
    monkeypatch.setenv("SOTTO_ORCH_PORT", "9001")
    monkeypatch.setenv("SOTTO_MODEL_FAST", "gemma4:custom")

    settings = Settings(_env_file=None)

    assert settings.database_url == "postgresql+asyncpg://sotto:pw@db:5432/sotto"
    assert settings.ollama_host == "http://ollama:11434"
    assert settings.orch_host == "0.0.0.0"
    assert settings.orch_port == 9001
    assert settings.model_fast == "gemma4:custom"


def test_redacted_summary_masks_database_password(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The log-facing summary masks the Postgres password in DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://sotto:s3cret@db:5432/sotto")

    summary = Settings(_env_file=None).redacted_summary()

    assert "s3cret" not in repr(summary)
    assert summary["database_url"] == "postgresql+asyncpg://sotto:***@db:5432/sotto"
    # Non-secret values pass through unchanged.
    assert summary["orch_host"] == "127.0.0.1"


def test_redacted_summary_leaves_sqlite_url_intact(clean_env: None) -> None:
    """A SQLite URL carries no secret, so the summary leaves it untouched."""
    summary = Settings(_env_file=None).redacted_summary()

    assert summary["database_url"] == "sqlite+aiosqlite:///./data/sotto.db"


def test_redacted_summary_masks_password_with_at_sign(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A password containing an ``@`` is fully masked, not partially leaked.

    Percent-encoded credentials are parsed by their last ``@`` separator, so no
    substring of the password may survive into the log-facing summary.
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://sotto:p%40ss@db:5432/sotto")

    summary = Settings(_env_file=None).redacted_summary()

    assert "ss" not in summary["database_url"]
    assert summary["database_url"] == "postgresql+asyncpg://sotto:***@db:5432/sotto"


def test_invalid_log_level_is_rejected(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """An out-of-set log level fails fast at construction, not deep in startup."""
    monkeypatch.setenv("SOTTO_LOG_LEVEL", "verbose")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_real_env_var_overrides_dotenv_file(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Precedence: a real environment variable wins over a ``.env`` file value."""
    env_file = tmp_path / ".env"
    env_file.write_text("SOTTO_ORCH_PORT=7001\n", encoding="utf-8")
    monkeypatch.setenv("SOTTO_ORCH_PORT", "7002")

    settings = Settings(_env_file=str(env_file))

    assert settings.orch_port == 7002
