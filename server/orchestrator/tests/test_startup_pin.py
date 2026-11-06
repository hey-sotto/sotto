# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the startup pin of the selected model (#418)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator import main
from orchestrator.eval.packaged import PackagedComparison, recommended_tag
from orchestrator.model.backends.ollama import ModelBackendError, ModelNotResidentError
from orchestrator.model.testing import EchoModelClient, FakeModelClient
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import model_usage


async def _pin_finished() -> None:
    """Wait for the background startup pin the running lifespan started."""
    task = main._startup_pin_task
    assert task is not None, "the lifespan started no startup pin"
    await task


@pytest.fixture(autouse=True)
def healthy_backend() -> Iterator[None]:
    """Answer `/health/ready`'s backend check as healthy, with no real engine."""
    main.app.dependency_overrides[main.get_model_client] = lambda: FakeModelClient(healthy=True)
    yield
    main.app.dependency_overrides.pop(main.get_model_client, None)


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
        await _pin_finished()
    assert startup_pin_client.pinned == ["pick:tag"]


async def test_startup_pins_sotto_model_when_nothing_is_picked(
    startup_pin_client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no pick, SOTTO_MODEL is pinned."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.setenv("SOTTO_MODEL", "env:tag")
    async with main.lifespan(main.app):
        await _pin_finished()
    assert startup_pin_client.pinned == ["env:tag"]


async def test_startup_pins_the_packaged_recommendation_by_default(
    startup_pin_client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With neither a pick nor SOTTO_MODEL, the packaged recommendation is pinned."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.delenv("SOTTO_MODEL", raising=False)
    async with main.lifespan(main.app):
        await _pin_finished()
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
            await _pin_finished()
            assert (await client.get("/health")).status_code == 200
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "could not load the selected model 'sotto-test-model:latest' at startup" in w
        and "ollama pull sotto-test-model" in w
        for w in warnings
    )


async def test_the_startup_pin_holds_background_work_off_until_it_ends(
    startup_pin_client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Like a switch's pin, the startup pin is a live turn for the background queue.

    So no extraction or warm sends the model a prompt while it loads, or before the
    anchor that follows it.
    """
    from orchestrator import models_rest
    from orchestrator.background_work import background_work

    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.setenv("SOTTO_MODEL", "env:tag")
    startup_pin_client.gate = asyncio.Event()
    before = background_work.live_turns
    async with main.lifespan(main.app):
        assert background_work.live_turns == before + 1
        startup_pin_client.gate.set()
        await _pin_finished()
        await models_rest.wait_for_pending_anchors()
        assert background_work.live_turns == before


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


async def test_startup_does_not_wait_for_a_slow_pin(
    startup_pin_client: Any, client: httpx.AsyncClient
) -> None:
    """The server answers while a cold load is still running, and readiness says so."""
    startup_pin_client.gate = asyncio.Event()  # the load never finishes on its own
    async with main.lifespan(main.app):
        assert (await client.get("/health")).status_code == 200
        ready = await client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json()["model"] == {
            "name": "sotto-test-model:latest",
            "state": "loading",
            "ready": False,
        }
        startup_pin_client.gate.set()
        await _pin_finished()
        loaded = (await client.get("/health/ready")).json()["model"]
        assert loaded == {"name": "sotto-test-model:latest", "state": "loaded", "ready": True}


_SECRET_URL = "http://10.9.8.7:11434/api/generate"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (
            ModelBackendError(f"backend rejected pin at {_SECRET_URL}", status_code=404),
            "not_pulled",
        ),
        (ModelNotResidentError(f"not resident at {_SECRET_URL}", status_code=502), "not_resident"),
        (ModelBackendError(f"cannot reach the model backend: {_SECRET_URL}"), "unreachable"),
        (ModelBackendError(f"backend rejected pin at {_SECRET_URL}", status_code=500), "error"),
        (RuntimeError(f"unexpected failure at {_SECRET_URL}"), "error"),
    ],
)
async def test_a_failed_startup_pin_reports_only_a_fixed_code(
    error: Exception,
    code: str,
    startup_pin_client: Any,
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed pin leaves the server ready and names the failure by code, never by text.

    The route is peer-exempt, so the exception text (which can carry the backend URL)
    stays in the server log.
    """
    startup_pin_client.fail_with = error
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            await _pin_finished()
            ready = await client.get("/health/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["model"] == {
        "name": "sotto-test-model:latest",
        "state": "failed",
        "ready": False,
        "code": code,
    }
    assert "10.9.8.7" not in ready.text
    assert _SECRET_URL in caplog.text, "the full reason belongs in the server log"


async def test_a_startup_pin_past_its_bound_fails_with_a_timeout(
    startup_pin_client: Any,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The startup pin shares the switch's bound; a load past it is the `timeout` code."""
    monkeypatch.setattr("orchestrator.models_rest._PIN_TIMEOUT_S", 0.05)
    startup_pin_client.gate = asyncio.Event()  # never set: the load hangs
    with caplog.at_level(logging.WARNING):
        async with main.lifespan(main.app):
            await _pin_finished()
            model = (await client.get("/health/ready")).json()["model"]
    assert model["state"] == "failed"
    assert model["code"] == "timeout"
    assert "within 0.05 s" in caplog.text


async def test_shutdown_cancels_a_startup_pin_still_running(startup_pin_client: Any) -> None:
    """Leaving the lifespan cancels a pin still loading and lets go of its model."""
    startup_pin_client.gate = asyncio.Event()
    async with main.lifespan(main.app):
        task = main._startup_pin_task
        assert task is not None
        await asyncio.sleep(0)
        assert model_usage.in_use("sotto-test-model:latest") == 1
    assert task.cancelled()
    assert startup_pin_client.pinned == []
    assert model_usage.in_use("sotto-test-model:latest") == 0


async def test_a_turn_during_the_startup_pin_is_served(
    startup_pin_client: Any, client: httpx.AsyncClient
) -> None:
    """A turn that arrives while the model loads is not held back by the pin."""
    startup_pin_client.gate = asyncio.Event()
    main.app.dependency_overrides[main.get_model_client] = EchoModelClient
    async with main.lifespan(main.app):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert response.status_code == 200
        assert response.json()["choices"][0]["message"]["content"] == "hi"
        assert not main._startup_pin_task.done()
