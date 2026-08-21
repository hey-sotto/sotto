# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the eval cell runner and /v1 equivalence calibration (#379)."""

from orchestrator.eval.runner import _applicable_think_modes, run_cell
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import Draw, EvalTask, LatencySample


def test_applicable_think_modes_runs_insensitive_task_once_when_off_not_requested():
    # A think-insensitive task must still run once even if the caller did not request
    # "off" (for example --think on); it must not silently vanish from the run. Which
    # mode it runs under does not change its result, so a single requested mode is fine.
    insensitive = EvalTask(
        dimension="single_step",
        task_id="x",
        channel="text",
        user_message="hi",
        think_sensitive=False,
    )
    assert _applicable_think_modes(insensitive, ["on"], force=False) == ["on"]
    # unchanged normal case: with "off" requested, an insensitive task runs off-only
    assert _applicable_think_modes(insensitive, ["off", "on"], force=False) == ["off"]
    # a think-sensitive task still runs every requested mode
    sensitive = EvalTask(
        dimension="single_step",
        task_id="y",
        channel="text",
        user_message="hi",
        think_sensitive=True,
    )
    assert _applicable_think_modes(sensitive, ["off", "on"], force=False) == ["off", "on"]


class ScriptedSurface:
    """A ModelSurface that replays a fixed, cycling list of outputs."""

    def __init__(self, outputs):
        self._outputs = list(outputs)
        self.i = 0

    async def generate(self, request, *, think):
        out = self._outputs[self.i % len(self._outputs)]
        self.i += 1
        return out


def _out(content="", tool_calls=None):
    return SurfaceOutput(
        content=content,
        tool_calls=tool_calls or [],
        latency=LatencySample(first_content_ms=100.0),
        finish_reason="stop",
    )


def _scorer(*, content, tool_calls, task):
    return Draw(passed=content == "Paris.", content=content)


async def test_run_cell_aggregates_n_draws():
    surface = ScriptedSurface([_out("Paris."), _out("Lyon."), _out("Paris.")])
    task = EvalTask(
        dimension="single_step", task_id="cap", channel="text", user_message="capital of France?"
    )
    result = await run_cell(
        task=task, tier="fast", think="off", model="m", surface=surface, scorer=_scorer, samples=3
    )
    assert result.stats.n == 3 and result.stats.passes == 2 and result.stats.unstable is True


async def test_equivalence_delta_zero_when_surfaces_agree():
    from orchestrator.eval.runner import equivalence_delta

    a = ScriptedSurface([_out("Paris."), _out("Paris."), _out("Paris.")])
    b = ScriptedSurface([_out("Paris."), _out("Paris."), _out("Paris.")])
    task = EvalTask(dimension="single_step", task_id="cap", channel="text", user_message="q")
    assert (
        await equivalence_delta(task, model="m", native_surface=a, production_surface=b, samples=3)
        == 0.0
    )


async def test_equivalence_delta_positive_when_surfaces_disagree():
    from orchestrator.eval.runner import equivalence_delta

    a = ScriptedSurface([_out("Paris."), _out("Paris."), _out("Paris.")])
    b = ScriptedSurface([_out("Lyon."), _out("Lyon."), _out("Lyon.")])
    task = EvalTask(dimension="single_step", task_id="cap", channel="text", user_message="q")
    assert (
        await equivalence_delta(task, model="m", native_surface=a, production_surface=b, samples=3)
        > 0.0
    )
