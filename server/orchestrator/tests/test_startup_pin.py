# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the startup pin of the selected model (#418)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator import main
from orchestrator.eval.packaged import PackagedComparison, recommended_tag
from orchestrator.model.backends.ollama import ModelBackendError
from orchestrator.model_prefs import ModelPrefs


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_startup_pins_the_persisted_pick(
    startup_pin_client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A model picked in an app is the one pinned, ahead of SOTTO_MODEL."""
    prefs = ModelPrefs(tmp_path / "p.json")
    prefs.set_active("pick:tag")
    monkeypatch.setattr(main, "model_prefs", prefs)
    monkeypatch.setenv("SOTTO_MODEL", "env:tag")
    async with main.lifespan(main.app):
        pass
    assert startup_pin_client.pinned == ["pick:tag"]


async def test_startup_pins_sotto_model_when_nothing_is_picked(
    startup_pin_client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no pick, SOTTO_MODEL is pinned."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.setenv("SOTTO_MODEL", "env:tag")
    async with main.lifespan(main.app):
        pass
    assert startup_pin_client.pinned == ["env:tag"]


async def test_startup_pins_the_packaged_recommendation_by_default(
    startup_pin_client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With neither a pick nor SOTTO_MODEL, the packaged recommendation is pinned."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.delenv("SOTTO_MODEL", raising=False)
    async with main.lifespan(main.app):
        pass
    assert startup_pin_client.pinned == [recommended_tag(main.packaged_comparison)]


async def test_a_failed_startup_pin_warns_and_the_server_still_starts(
    startup_pin_client: Any,
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A model that will not load is a warning naming the pull command, not a crash."""
    startup_pin_client.fail_with = ModelBackendError("model 'sotto-test-model:latest' not found")
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            assert (await client.get("/health")).status_code == 200
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "could not load the selected model 'sotto-test-model:latest' at startup" in w
        and "ollama pull sotto-test-model" in w
        for w in warnings
    )


async def test_a_client_without_pin_skips_the_startup_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model client with no pin support is skipped silently."""
    monkeypatch.setattr(main, "_startup_pin_client", lambda: None)
    async with main.lifespan(main.app):
        pass


async def test_startup_warns_about_removed_model_settings(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The lifespan names any removed model environment variable that is still set."""
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "gemma4:31b-it-qat")
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            pass
    assert any("SOTTO_MODEL_QUALITY" in r.getMessage() for r in caplog.records)


async def test_startup_names_the_eval_data_it_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """With a comparison loaded, startup says which directory it came from."""
    comparison = PackagedComparison(recommended="rec:tag", rows={})
    monkeypatch.setattr(main, "packaged_comparison", comparison)
    monkeypatch.setattr(main, "_eval_data_dir", tmp_path)
    with caplog.at_level(logging.INFO, logger="orchestrator.main"):
        async with main.lifespan(main.app):
            pass
    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any(str(tmp_path) in line and "rec:tag" in line for line in lines)


async def test_startup_warns_when_no_comparison_was_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """A missing comparison is a startup warning naming the directory and the fix."""
    monkeypatch.setattr(main, "packaged_comparison", None)
    monkeypatch.setattr(main, "_eval_data_dir", tmp_path)
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            pass
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        f"no model comparison found in {tmp_path}" in w and "SOTTO_EVAL_DATA_DIR" in w
        for w in warnings
    )
