# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for run_suite orchestration (#379)."""

from __future__ import annotations

import pytest

from orchestrator.eval.runner import run_suite
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import CellKey, LatencySample
from orchestrator.prompt_notes import fixed_prompt_notes, no_prompt_notes, notes_sha256


def _surface_factory(outputs, requests=None):
    class S:
        def __init__(self):
            self.i = 0

        async def generate(self, request, *, think):
            if requests is not None:
                requests.append(request)
            o = outputs[self.i % len(outputs)]
            self.i += 1
            return SurfaceOutput(
                content=o,
                tool_calls=[],
                latency=LatencySample(first_content_ms=120.0),
                finish_reason="stop",
            )

    return S()


async def test_run_suite_reports_progress_and_builds_report():
    progress = []
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=2,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda tier, think: _surface_factory(["Paris.", "Paris."]),
        on_progress=lambda ev: progress.append(ev),
        host_label="local",
    )
    assert report.model_tag == "m"
    assert report.suite_version == "v1"
    assert any(d.dimension == "single_step" for d in report.dimensions)
    assert progress  # at least one cell reported
    first = progress[0]
    assert isinstance(first["cell"], CellKey)
    assert first["total"] >= first["done"] >= 1
    assert report.generated_at == ""  # the caller stamps the timestamp


async def test_run_suite_skips_think_on_for_insensitive_tasks():
    seen: list[str] = []

    def factory(tier, think):
        seen.append(think)
        return _surface_factory(["Paris."])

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
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off", "on"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=factory,
        taskset_override={"single_step": override},
    )
    # think=on must be skipped for a think-insensitive task, so no cell runs it.
    tasks = [t for d in report.dimensions for t in d.tasks]
    assert tasks and all(t.think == "off" for t in tasks)


async def test_run_suite_excludes_host_dimensions_with_a_note():
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step", "memory"],
        suite_version="v1",
        surface_for=lambda tier, think: _surface_factory(["Paris."]),
    )
    dims = {d.dimension for d in report.dimensions}
    assert "memory" not in dims  # host-behavior dimension is not model-scored here
    assert any("memory" in note for note in report.notes)


async def test_run_suite_rejects_unknown_dimension():
    with pytest.raises(ValueError, match="unknown dimension"):
        await run_suite(
            model="m",
            tiers=["fast"],
            think_modes=["off"],
            samples=1,
            dimensions=["single_step", "not_a_real_dimension"],
            suite_version="v1",
            surface_for=lambda tier, think: _surface_factory(["Paris."]),
        )


async def test_run_suite_runs_multi_step_through_the_agent_loop():
    # A loop dimension must be driven through the real agent loop, not a single
    # surface turn. With a scripted client replaying each task's model_script and
    # the fixture's canned tool_results, every multi_step task scores correctly
    # (a single-turn path fails the multi-hop tasks like calendar_alarm).
    from orchestrator.eval.dimensions.multi_step import build_scripted_model
    from orchestrator.model.router import ModelRouter

    router = ModelRouter({"fast": "m", "quality": "m"})
    router.set_active("m")

    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["multi_step"],
        suite_version="v1",
        surface_for=lambda tier, think: None,  # unused for a loop-only run
        client_for=lambda tier, think, task: build_scripted_model(task),
        router=router,
    )
    tasks = [t for d in report.dimensions for t in d.tasks]
    assert tasks and all(t.think == "off" for t in tasks)  # loop runs think-off only
    ids = {t.task_id for t in tasks}
    assert "calendar_alarm" in ids  # the multi-hop task the single-turn path could not score
    assert all(t.stats.rate == 1.0 for t in tasks)
    assert all(t.latency_p50 is None for t in tasks)  # loop latency is not representative


async def test_run_suite_requires_client_and_router_for_a_loop_dimension():
    with pytest.raises(ValueError, match="requires both client_for and router"):
        await run_suite(
            model="m",
            tiers=["fast"],
            think_modes=["off"],
            samples=1,
            dimensions=["multi_step"],
            suite_version="v1",
            surface_for=lambda tier, think: None,
        )


async def test_run_suite_records_notes_hash_and_sends_notes():
    requests = []
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda tier, think: _surface_factory(["Paris."], requests),
        notes_for=fixed_prompt_notes("Be terse."),
    )
    assert report.prompt_notes_used is True
    assert report.prompt_notes_sha256 == notes_sha256("Be terse.")
    assert requests
    assert all("## Notes for this model" in r.messages[0].content for r in requests)


async def test_run_suite_without_notes_records_none():
    requests = []
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda tier, think: _surface_factory(["Paris."], requests),
        notes_for=no_prompt_notes,
    )
    assert report.prompt_notes_used is False
    assert report.prompt_notes_sha256 is None
    assert all("## Notes for this model" not in r.messages[0].content for r in requests)


async def test_loop_task_uses_the_notes_and_keeps_draws():
    from orchestrator.eval.dimensions.multi_step import build_scripted_model
    from orchestrator.model.router import ModelRouter

    router = ModelRouter({"fast": "m", "quality": "m"})
    router.set_active("m")
    clients = []

    def client_for(tier, think, task):
        client = build_scripted_model(task)
        clients.append(client)
        return client

    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=2,
        dimensions=["multi_step"],
        suite_version="v1",
        surface_for=lambda tier, think: None,
        client_for=client_for,
        router=router,
        keep_draws=True,
        notes_for=fixed_prompt_notes("Be terse."),
    )
    task = report.dimensions[0].tasks[0]
    assert len(task.draws) == 2
    assert task.draws[0].content is not None
    assert task.draws[0].tool_calls is not None
    assert clients
    assert all("Be terse." in c.calls[0].messages[0].content for c in clients)


async def test_loop_task_drops_draws_by_default():
    from orchestrator.eval.dimensions.multi_step import build_scripted_model
    from orchestrator.model.router import ModelRouter

    router = ModelRouter({"fast": "m", "quality": "m"})
    router.set_active("m")
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["multi_step"],
        suite_version="v1",
        surface_for=lambda tier, think: None,
        client_for=lambda tier, think, task: build_scripted_model(task),
        router=router,
    )
    assert all(t.draws == [] for d in report.dimensions for t in d.tasks)


async def test_run_suite_records_an_empty_lookup_as_no_notes():
    requests = []
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda tier, think: _surface_factory(["Paris."], requests),
        notes_for=lambda tag: "",
    )
    assert report.prompt_notes_used is False
    assert report.prompt_notes_sha256 is None
    assert all("## Notes for this model" not in r.messages[0].content for r in requests)


@pytest.mark.parametrize("pin", [None, "other"])
async def test_run_suite_refuses_a_loop_router_that_resolves_another_model(pin):
    from orchestrator.eval.dimensions.multi_step import build_scripted_model
    from orchestrator.model.router import ModelRouter

    router = ModelRouter({"fast": "m", "quality": "other"})
    router.set_active(pin)
    with pytest.raises(ValueError, match="other"):
        await run_suite(
            model="m",
            tiers=["fast"],
            think_modes=["off"],
            samples=1,
            dimensions=["multi_step"],
            suite_version="v1",
            surface_for=lambda tier, think: None,
            client_for=lambda tier, think, task: build_scripted_model(task),
            router=router,
        )


async def test_run_suite_accepts_a_loop_router_spelling_the_model_canonically():
    from orchestrator.eval.dimensions.multi_step import build_scripted_model
    from orchestrator.model.router import ModelRouter

    router = ModelRouter({"fast": "m:latest", "quality": "m:latest"})
    report = await run_suite(
        model="m",
        tiers=["fast"],
        think_modes=["off"],
        samples=1,
        dimensions=["multi_step"],
        suite_version="v1",
        surface_for=lambda tier, think: None,
        client_for=lambda tier, think, task: build_scripted_model(task),
        router=router,
    )
    assert report.dimensions


async def test_a_two_tier_run_emits_no_tier_verdicts():
    report = await run_suite(
        model="m",
        tiers=["fast", "quality"],
        think_modes=["off"],
        samples=2,
        dimensions=["single_step"],
        suite_version="v1",
        surface_for=lambda tier, think: _surface_factory(["Paris.", "Paris."]),
        on_progress=lambda ev: None,
        host_label="local",
    )
    assert {t.tier for d in report.dimensions for t in d.tasks} == {"fast", "quality"}
    assert report.verdicts == []
