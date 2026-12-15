# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the residency watchdog: reload the served model when another client evicts it."""

from __future__ import annotations

from typing import Any

import pytest

from orchestrator import main
from orchestrator.config import ResidencyConfig, load_residency_config

CONFIG = ResidencyConfig(interval_s=60.0, holdoff_s=600.0)


class _Client:
    """A model client that reports a settable resident set and records pins."""

    def __init__(self, loaded: list[str]) -> None:
        self.loaded = loaded
        self.pinned: list[str] = []

    async def loaded_models(self) -> list[dict[str, Any]]:
        return [{"name": name} for name in self.loaded]

    async def digest_of(self, tag: str) -> str | None:
        return None

    async def pin(self, tag: str) -> None:
        self.pinned.append(tag)
        self.loaded = [tag]


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Wire a fake client, a fixed served tag, and an anchor recorder into main."""
    state: dict[str, Any] = {"anchored": [], "now": 1000.0}
    state["client"] = _Client(["other:tag"])

    async def anchor(client: object, tag: str, *, quiet: bool = False) -> None:
        state["anchored"].append(tag)

    monkeypatch.setattr(main, "get_model_client", lambda: state["client"])
    monkeypatch.setattr(main, "selected_model", lambda: "served:tag")
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    monkeypatch.setattr(main, "_agents_stopped", lambda: False)
    monkeypatch.setattr(main, "anchor_prompt_cache", anchor)
    monkeypatch.setattr(main.time, "monotonic", lambda: state["now"])
    main._foreign_first_seen.clear()
    return state


async def test_reloads_and_anchors_once_the_holdoff_passes(setup: dict[str, Any]) -> None:
    await main._run_residency_check(CONFIG)
    assert setup["client"].pinned == []  # just seen: hold off
    setup["now"] += 601
    await main._run_residency_check(CONFIG)
    assert setup["client"].pinned == ["served:tag"]
    assert setup["anchored"] == ["served:tag"]


async def test_a_nothing_loaded_runner_reloads_at_once(setup: dict[str, Any]) -> None:
    setup["client"].loaded = []
    await main._run_residency_check(CONFIG)
    assert setup["client"].pinned == ["served:tag"]


async def test_leaves_a_resident_model_alone(setup: dict[str, Any]) -> None:
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 10_000
    await main._run_residency_check(CONFIG)
    assert setup["client"].pinned == []
    assert setup["anchored"] == []


async def test_a_newly_loaded_other_model_restarts_the_holdoff(setup: dict[str, Any]) -> None:
    await main._run_residency_check(CONFIG)
    setup["now"] += 601
    setup["client"].loaded = ["third:tag"]  # a different model replaced it
    await main._run_residency_check(CONFIG)
    assert setup["client"].pinned == []


@pytest.mark.parametrize("flag", ["_store_locked", "_agents_stopped"])
async def test_does_nothing_while_locked_or_agents_stopped(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    monkeypatch.setattr(main, flag, lambda: True)
    setup["client"].loaded = []
    await main._run_residency_check(CONFIG)
    assert setup["client"].pinned == []


def test_config_defaults_and_overrides() -> None:
    assert load_residency_config({}) == ResidencyConfig(60.0, 600.0)
    cfg = load_residency_config(
        {"SOTTO_RESIDENCY_INTERVAL_S": "0", "SOTTO_RESIDENCY_HOLDOFF_S": "30"}
    )
    assert cfg == ResidencyConfig(0.0, 30.0)
    bad = load_residency_config(
        {"SOTTO_RESIDENCY_INTERVAL_S": "x", "SOTTO_RESIDENCY_HOLDOFF_S": "-5"}
    )
    assert bad == ResidencyConfig(60.0, 600.0)


async def test_a_client_without_digest_of_is_skipped(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Bare:
        def __init__(self) -> None:
            self.pinned: list[str] = []

        async def loaded_models(self) -> list[dict[str, Any]]:
            return []

        async def pin(self, tag: str) -> None:
            self.pinned.append(tag)

    bare = _Bare()
    monkeypatch.setattr(main, "get_model_client", lambda: bare)
    await main._run_residency_check(CONFIG)
    assert bare.pinned == []
