# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the temperature sweep (#379)."""

from __future__ import annotations

import pytest

from orchestrator.eval.report import render_sweep
from orchestrator.eval.runner import run_sweep
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import LatencySample


def _surface(content: str):
    class S:
        async def generate(self, request, *, think):
            return SurfaceOutput(
                content=content,
                tool_calls=[],
                latency=LatencySample(first_content_ms=120.0),
                finish_reason="stop",
            )

    return S()


async def test_run_sweep_produces_a_report_per_temperature():
    sweep = await run_sweep(
        model="m",
        tiers=["fast"],
        temperatures=[0.0, 0.7],
        samples=3,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface("Paris."),
    )
    assert [t for t, _ in sweep] == [0.0, 0.7]
    assert all(report.suite_version == "v1" for _, report in sweep)

    # temperature 0 forces a single deterministic draw regardless of --samples.
    t0_report = sweep[0][1]
    assert {task.stats.n for d in t0_report.dimensions for task in d.tasks} == {1}
    # a nonzero temperature honors the requested sample count.
    t7_report = sweep[1][1]
    assert {task.stats.n for d in t7_report.dimensions for task in d.tasks} == {3}


async def test_run_sweep_excludes_loop_dimensions_with_a_note():
    sweep = await run_sweep(
        model="m",
        tiers=["fast"],
        temperatures=[0.3],
        samples=1,
        dimensions=["single_step", "multi_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface("Paris."),
    )
    _, report = sweep[0]
    dims = {d.dimension for d in report.dimensions}
    assert "multi_step" not in dims  # a loop dimension does not vary with temperature
    assert any("multi_step" in note for note in report.notes)


async def test_run_sweep_requires_a_single_turn_dimension():
    with pytest.raises(ValueError, match="single-turn dimension"):
        await run_sweep(
            model="m",
            tiers=["fast"],
            temperatures=[0.0],
            samples=1,
            dimensions=["multi_step"],
            suite_version="v1",
            surface_for=lambda t, k: _surface("Paris."),
        )


async def test_render_sweep_has_a_column_per_temperature_and_a_row_per_dimension():
    sweep = await run_sweep(
        model="gemma4:26b-mlx",
        tiers=["fast"],
        temperatures=[0.0, 0.7],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda t, k: _surface("Paris."),
    )
    out = render_sweep(sweep)
    assert "temperature sweep" in out
    assert "t=0.00" in out and "t=0.70" in out
    assert "single_step" in out
    assert "gemma4:26b-mlx" in out


def test_render_sweep_handles_no_results():
    assert "No temperature sweep" in render_sweep([])
