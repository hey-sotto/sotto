# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the process tool-dispatcher composition (main._build_tool_dispatcher).

Tool dispatch is off by default: the endpoints then pass no dispatcher and the
agent loop stays a single model step. When enabled, the composition wires the
server-side tools (web_search when a SearXNG URL is configured) into the
dispatcher. These assert the on/off gating and that web_search is registered,
without any network.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from orchestrator import main
from orchestrator.model.types import ToolCall, ToolSpec
from orchestrator.tools_channel import SidecarControlChannel


def _web_search_spec() -> ToolSpec:
    return ToolSpec(
        name="web_search", description="d", parameters={}, executor="server", risk="low"
    )


def test_dispatcher_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the feature flag unset, the composition yields no dispatcher."""
    monkeypatch.delenv("SOTTO_TOOLS_ENABLED", raising=False)
    assert main._build_tool_dispatcher() is None


def test_flag_off_disables_the_dispatcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit falsey flag also yields no dispatcher."""
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "false")
    assert main._build_tool_dispatcher() is None


async def test_enabled_dispatcher_registers_web_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """When enabled with a SearXNG URL, web_search is a registered server tool.

    A dispatch with a missing query resolves to a client ``error`` (invalid
    arguments), not ``not_implemented``: the executor is wired, it just rejects the
    empty call before any network. This proves registration without a live backend.
    """
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "true")
    monkeypatch.setenv("SOTTO_SEARXNG_URL", "http://searxng.local")
    dispatcher = main._build_tool_dispatcher()
    assert dispatcher is not None

    result = await dispatcher.dispatch(
        ToolCall(id="c1", name="web_search", arguments={}),
        _web_search_spec(),
        requires_confirmation=False,
    )
    assert result.error is not None
    assert result.error["code"] != "not_implemented"


async def test_enabled_without_searxng_leaves_web_search_unimplemented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enabled but with no SearXNG URL: web_search has no executor and is unavailable."""
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "true")
    monkeypatch.delenv("SOTTO_SEARXNG_URL", raising=False)
    dispatcher = main._build_tool_dispatcher()
    assert dispatcher is not None

    result = await dispatcher.dispatch(
        ToolCall(id="c1", name="web_search", arguments={"query": "x"}),
        _web_search_spec(),
        requires_confirmation=False,
    )
    assert result.status == "unavailable"
    assert result.error is not None
    assert result.error["code"] == "not_implemented"


async def test_lifespan_keeps_the_control_channel_attached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The lifespan starts the control channel's attach loop and stops it on shutdown.

    The sidecar socket here does not exist, so every attach fails and the loop
    keeps retrying; shutdown must still end it cleanly.
    """
    monkeypatch.setenv("SOTTO_TOOLS_ENABLED", "true")
    monkeypatch.setenv("SOTTO_SIDECAR_SOCKET", str(tmp_path / "absent.sock"))
    dispatcher = main._build_tool_dispatcher()
    assert dispatcher is not None
    channel = dispatcher.channel
    assert isinstance(channel, SidecarControlChannel)
    monkeypatch.setattr(main, "_tool_dispatcher", dispatcher)
    monkeypatch.setattr(main, "sync_acceptor", None)

    assert not channel.running
    async with main.lifespan(main.app):
        assert channel.running
    assert not channel.running


async def test_lifespan_shutdown_runs_every_step_when_one_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failing shutdown step is logged with its traceback, and the rest still run."""
    closed: list[str] = []

    class _Raising:
        """A closer whose ``aclose`` fails, after recording that it ran."""

        def __init__(self, name: str) -> None:
            self.name = name

        async def start(self) -> None:
            return None

        def restore_caps(self, reports: object) -> None:
            return None

        async def aclose(self) -> None:
            closed.append(self.name)
            raise RuntimeError(f"{self.name} would not close")

    class _Acceptor:
        async def start(self) -> None:
            return None

        async def aclose(self) -> None:
            closed.append("acceptor")

    sweeper_cancelled = asyncio.Event()

    async def sweep(*_args: object) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            sweeper_cancelled.set()
            raise

    async def pin_forever() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            closed.append("pin")
            raise

    async def releases() -> None:
        closed.append("releases")

    monkeypatch.setattr(main, "_control_channel", lambda: _Raising("control"))
    monkeypatch.setattr(main, "sync_acceptor", _Acceptor())
    monkeypatch.setattr(main, "sync_hub", _Raising("hub"))
    monkeypatch.setattr(main, "_retention_sweep_loop", sweep)
    monkeypatch.setattr(main, "_start_startup_pin", lambda: asyncio.create_task(pin_forever()))
    monkeypatch.setattr(main, "cancel_pending_releases", releases)

    with caplog.at_level(logging.ERROR, logger="orchestrator.main"):
        async with main.lifespan(main.app):
            await asyncio.sleep(0)

    assert closed == ["control", "acceptor", "hub", "pin", "releases"]
    assert sweeper_cancelled.is_set()
    failures = [r for r in caplog.records if r.levelno >= logging.ERROR and r.exc_info]
    assert len(failures) == 2
