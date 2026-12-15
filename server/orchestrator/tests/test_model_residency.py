# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the residency watchdog: reload the served model when another client evicts it."""

from __future__ import annotations

from typing import Any

import pytest

from orchestrator import main
from orchestrator.config import ResidencyConfig, load_residency_config

CONFIG = ResidencyConfig(interval_s=60.0, holdoff_s=600.0, keepwarm_s=120.0)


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
    state: dict[str, Any] = {"anchored": [], "now": 1000.0, "key": "warm:a"}
    state["client"] = _Client(["other:tag"])

    async def anchor(client: object, tag: str, *, quiet: bool = False) -> None:
        state["anchored"].append(tag)
        main._remember_anchored(state["key"], tag)

    monkeypatch.setattr(main, "get_model_client", lambda: state["client"])
    monkeypatch.setattr(main, "selected_model", lambda: "served:tag")
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    monkeypatch.setattr(main, "_agents_stopped", lambda: False)
    monkeypatch.setattr(main, "anchor_prompt_cache", anchor)
    monkeypatch.setattr(main.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(main, "_anchor_context", lambda: object())
    monkeypatch.setattr(main, "_warm_key_for", lambda ctx: state["key"])

    async def inline(fn: Any, *args: Any) -> Any:
        return fn(*args)

    monkeypatch.setattr(main, "store_call", inline)
    monkeypatch.setattr(main, "_last_anchor", (state["client"], "served:tag"))
    monkeypatch.setattr(main, "_anchored_warm_key", "warm:a")
    monkeypatch.setattr(main, "_warmed_at", 1000.0)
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
    setup["now"] += 10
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
    assert load_residency_config({}) == ResidencyConfig(60.0, 600.0, 60.0)
    cfg = load_residency_config(
        {
            "SOTTO_RESIDENCY_INTERVAL_S": "0",
            "SOTTO_RESIDENCY_HOLDOFF_S": "30",
            "SOTTO_KEEPWARM_INTERVAL_S": "0",
        }
    )
    assert cfg == ResidencyConfig(0.0, 30.0, 0.0)
    bad = load_residency_config(
        {
            "SOTTO_RESIDENCY_INTERVAL_S": "x",
            "SOTTO_RESIDENCY_HOLDOFF_S": "-5",
            "SOTTO_KEEPWARM_INTERVAL_S": "nope",
        }
    )
    assert bad == ResidencyConfig(60.0, 600.0, 60.0)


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


# The runner drops its whole prompt-cache trie while idle (host memory pressure, not age), so a
# resident model's anchored prompt is sent again every ``keepwarm_s``.


async def test_a_resident_model_is_anchored_again_once_the_warmth_is_old(
    setup: dict[str, Any],
) -> None:
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 119
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == []  # warmed 119 s ago: still fresh
    setup["now"] += 2
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == ["served:tag"]
    setup["now"] += 60
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == ["served:tag"]  # the anchor restarted the clock


async def test_keepwarm_off_sends_nothing(setup: dict[str, Any]) -> None:
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 10_000
    await main._run_residency_check(ResidencyConfig(60.0, 600.0, 0.0))
    assert setup["anchored"] == []


async def test_keepwarm_waits_for_the_first_anchor(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "_last_anchor", None)
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 10_000
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == []


async def test_keepwarm_leaves_a_changed_prompt_to_the_caps_reanchor(
    setup: dict[str, Any],
) -> None:
    """A cold read of another tool block would evict the snapshot turns resume from."""
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 10_000
    setup["key"] = "warm:other"
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == []


async def test_keepwarm_repairs_an_anchor_that_never_finished(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "_anchored_warm_key", None)  # the startup anchor gave up
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 10_000
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == ["served:tag"]


async def test_keepwarm_skips_a_locked_store_and_stopped_agents(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    setup["client"].loaded = ["served:tag"]
    setup["now"] += 10_000
    monkeypatch.setattr(main, "_store_locked", lambda: True)
    await main._run_residency_check(CONFIG)
    assert setup["anchored"] == []
