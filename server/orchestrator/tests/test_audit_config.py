# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for audit retention and privacy configuration (tools.md section 7.4).

The three knobs the deployment owns: ``SOTTO_AUDIT_RETENTION`` (off by default, a
duration window, or indefinite), and ``SOTTO_AUDIT_DEBUG`` (off by default, opts
into recording argument content). These tests pin the parsing of each and the
derived predicates the write path and sweeper read.
"""

from __future__ import annotations

import pytest

from orchestrator.config import (
    DEFAULT_AUDIT_DEBUG,
    DEFAULT_AUDIT_RETENTION,
    AuditConfig,
    AuditRetention,
    load_audit_config,
    parse_audit_retention,
)


def test_retention_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env set, retention is off (privacy-maximal) and debug is off."""
    monkeypatch.delenv("SOTTO_AUDIT_RETENTION", raising=False)
    monkeypatch.delenv("SOTTO_AUDIT_DEBUG", raising=False)

    config = load_audit_config()

    assert DEFAULT_AUDIT_RETENTION == "off"
    assert DEFAULT_AUDIT_DEBUG is False
    assert config.retention.mode == "off"
    assert config.retention.records is False
    assert config.retention.sweeps is False
    assert config.debug is False
    assert config.recording_argument_content is False


def test_parse_off_is_case_insensitive_and_blank_tolerant() -> None:
    """``off``, blank, and mixed case all parse to the no-write off mode."""
    for raw in ("off", "OFF", "  Off  ", ""):
        assert parse_audit_retention(raw) == AuditRetention(mode="off")


def test_parse_indefinite() -> None:
    """``indefinite`` records forever and never sweeps."""
    retention = parse_audit_retention("indefinite")
    assert retention == AuditRetention(mode="indefinite")
    assert retention.records is True
    assert retention.sweeps is False


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("30m", 30 * 60),
        ("24h", 24 * 3600),
        ("14d", 14 * 86400),
        ("1m", 60),
    ],
)
def test_parse_duration_windows(raw: str, seconds: float) -> None:
    """A minute/hour/day duration parses to a sweeping window of that length."""
    retention = parse_audit_retention(raw)
    assert retention.mode == "window"
    assert retention.window_seconds == seconds
    assert retention.records is True
    assert retention.sweeps is True


@pytest.mark.parametrize("raw", ["30", "5w", "-1h", "0h", "1.5d", "abc", "h", "30 m"])
def test_parse_rejects_bad_windows(raw: str) -> None:
    """An unparseable or non-positive window is a startup error, not a silent off."""
    with pytest.raises(ValueError, match="SOTTO_AUDIT_RETENTION"):
        parse_audit_retention(raw)


def test_load_audit_config_reads_window_and_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    """Env sets the window and turns argument-content recording on."""
    monkeypatch.setenv("SOTTO_AUDIT_RETENTION", "24h")
    monkeypatch.setenv("SOTTO_AUDIT_DEBUG", "true")

    config = load_audit_config()

    assert config == AuditConfig(
        retention=AuditRetention(mode="window", window_seconds=24 * 3600),
        debug=True,
    )
    assert config.recording_argument_content is True


def test_debug_without_retention_records_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Debug on but retention off still records nothing: no trail to put PII in."""
    monkeypatch.setenv("SOTTO_AUDIT_RETENTION", "off")
    monkeypatch.setenv("SOTTO_AUDIT_DEBUG", "on")

    config = load_audit_config()

    assert config.debug is True
    assert config.retention.records is False
    assert config.recording_argument_content is False


def test_load_audit_config_raises_on_bad_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed window fails the load loudly rather than defaulting to off."""
    monkeypatch.setenv("SOTTO_AUDIT_RETENTION", "banana")

    with pytest.raises(ValueError, match="SOTTO_AUDIT_RETENTION"):
        load_audit_config()
