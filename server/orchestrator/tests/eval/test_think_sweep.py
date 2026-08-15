# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the thinking-effort sweep (#379 / #402)."""

from __future__ import annotations

import json

import httpx
import pytest

from orchestrator.eval.fidelity import build_request
from orchestrator.eval.report import render_think_sweep
from orchestrator.eval.runner import run_think_sweep
from orchestrator.eval.surfaces import NativeChatSurface, SurfaceOutput
from orchestrator.eval.types import EvalTask, LatencySample


def _surface_factory(content: str):
    class S:
        async def generate(self, request, *, think):
            # latency varies with think level so the report shows a TTFT column
            ttft = 120.0 if think == "off" else 480.0
            return SurfaceOutput(
                content=content,
                tool_calls=[],
                latency=LatencySample(first_content_ms=ttft),
                finish_reason="stop",
            )

    return S()


async def test_run_think_sweep_forces_every_level_on_every_task():
    # A think-insensitive task must still run at each level under force_think, so the
    # sweep table is uniform (no ragged cells).
    override = [
        {
            "task_id": "insensitive",
            "channel": "text",
            "user_message": "hi",
            "scorer": "single_fact",
            "params": {"any_of": ["paris"]},
            "think_sensitive": False,
        }
    ]
    sweep = await run_think_sweep(
        model="m",
        tiers=["fast"],
        think_levels=["off", "on", "high"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("Paris."),
        taskset_override={"single_step": override},
    )
    assert [level for level, _ in sweep] == ["off", "on", "high"]
    for _, report in sweep:
        tasks = [t for d in report.dimensions for t in d.tasks]
        assert tasks  # the insensitive task ran at every level (force_think)


async def test_run_think_sweep_requires_a_single_turn_dimension():
    with pytest.raises(ValueError, match="single-turn dimension"):
        await run_think_sweep(
            model="m",
            tiers=["fast"],
            think_levels=["off", "on"],
            samples=1,
            dimensions=["multi_step"],
            suite_version="v1",
            surface_for=lambda t, k: _surface_factory("x"),
        )


async def test_render_think_sweep_shows_levels_quality_latency_and_request_types():
    sweep = await run_think_sweep(
        model="gemma4:26b-mlx",
        tiers=["fast"],
        think_levels=["off", "high"],
        samples=1,
        dimensions=["single_step", "tool_selection"],
        suite_version="v1",
        surface_for=lambda t, k: _surface_factory("Paris."),
    )
    out = render_think_sweep(sweep)
    assert "thinking sweep" in out
    assert "think=off" in out and "think=high" in out
    assert "By dimension:" in out and "By request type:" in out
    # request-type rows: single_step carries reflexive + deep_reasoning, tools are single_tool
    assert "reflexive" in out and "single_tool" in out
    assert "ms" in out  # a content-TTFT figure per cell


def test_render_think_sweep_handles_no_results():
    assert "No thinking sweep" in render_think_sweep([])


# --- the surface maps graded levels to the native think field ------------------


async def test_native_surface_passes_graded_think_level_verbatim():
    captured = {}

    def handle(request: httpx.Request):
        captured.update(json.loads(request.content))
        return httpx.Response(200, content='{"done": true}\n')

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    surface = NativeChatSurface("http://x", http_client=client)
    task = EvalTask(dimension="single_step", task_id="t", channel="text", user_message="hi")
    req = build_request(task, model="m")

    await surface.generate(req, think="off")
    assert captured["think"] is False
    await surface.generate(req, think="on")
    assert captured["think"] is True
    await surface.generate(req, think="high")
    assert captured["think"] == "high"  # graded level passed through verbatim
