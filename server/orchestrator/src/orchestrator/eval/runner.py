# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Cell orchestration and /v1 equivalence calibration for the eval (#379).

A "cell" is one task run repeatedly (N draws) under one tier/think mode against
one surface, reduced to a TaskResult. Suite-level orchestration (running every
task across every cell) is a later task and does not live here yet.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable

from .fidelity import build_request
from .sampling import aggregate
from .surfaces import ModelSurface
from .types import Draw, EvalTask, LatencySample, TaskResult

Scorer = Callable[..., Draw]


def _median_latency(draws: list[Draw]) -> LatencySample | None:
    """Compute the per-field median latency across a set of draws.

    Arguments:
        draws: The draws to aggregate. Draws with no latency sample are
            ignored.

    Returns:
        A LatencySample whose fields are the median of each measured field
        across the draws, or None when no draw carries a latency sample.
    """
    samples = [d.latency for d in draws if d.latency is not None]
    if not samples:
        return None

    def med(attr: str) -> float | None:
        vals = [getattr(sample, attr) for sample in samples if getattr(sample, attr) is not None]
        return statistics.median(vals) if vals else None

    return LatencySample(
        first_token_ms=med("first_token_ms"),
        first_content_ms=med("first_content_ms"),
        reasoning_onset_ms=med("reasoning_onset_ms"),
        first_closed_sentence_ms=med("first_closed_sentence_ms"),
        first_tool_call_ms=med("first_tool_call_ms"),
        total_wall_ms=med("total_wall_ms"),
        tokens_per_sec=med("tokens_per_sec"),
    )


async def run_cell(
    *,
    task: EvalTask,
    tier: str,
    think: str,
    model: str,
    surface: ModelSurface,
    scorer: Scorer,
    samples: int,
    temperature: float = 0.0,
    seed: int | None = None,
    keep_draws: bool = False,
) -> TaskResult:
    """Run one task N times against one surface and aggregate the result.

    Arguments:
        task: The eval task to run.
        tier: The model tier label recorded on the result.
        think: The think mode label recorded on the result.
        model: The resolved backend model tag to request.
        surface: The ModelSurface to generate against.
        scorer: The scorer used to judge each draw.
        samples: The number of draws to sample.
        temperature: Sampling temperature passed to the request.
        seed: Optional base seed. When set, each draw's request is seeded
            with ``seed + i`` for draw index ``i``.
        keep_draws: Whether to keep the individual draws on the result.

    Returns:
        The TaskResult aggregating all sampled draws.
    """
    draws: list[Draw] = []
    for i in range(samples):
        req = build_request(
            task,
            model=model,
            temperature=temperature,
            seed=(seed + i if seed is not None else None),
        )
        out = await surface.generate(req, think=think)
        draw = scorer(content=out.content, tool_calls=out.tool_calls, task=task)
        draw.content = out.content
        draw.tool_calls = out.tool_calls
        draw.latency = out.latency
        draws.append(draw)

    stats = aggregate(draws, flag_unstable=(samples > 1))
    return TaskResult(
        dimension=task.dimension,
        task_id=task.task_id,
        tier=tier,
        think=think,
        stats=stats,
        latency_p50=_median_latency(draws),
        draws=draws if keep_draws else [],
    )


async def equivalence_delta(
    task: EvalTask,
    *,
    model: str,
    native_surface: ModelSurface,
    production_surface: ModelSurface,
    samples: int = 3,
) -> float:
    """Measure the fraction of draws where native and production content diverge.

    Compares NativeChatSurface (think off) against ProductionSurface on the
    same task, to calibrate that the eval harness's native-path measurements
    represent what production traffic actually experiences (#379 section 3.2).

    Arguments:
        task: The eval task to run.
        model: The resolved backend model tag to request.
        native_surface: The native `/api/chat` surface, run with thinking off.
        production_surface: The production OllamaModelClient surface.
        samples: The number of paired draws to compare.

    Returns:
        The fraction of paired draws (0.0 to 1.0) where the two surfaces'
        content or format-cleanliness disagreed. Returns 0.0 when samples is
        zero.
    """
    from .scoring import is_format_clean

    diverged = 0
    for i in range(samples):
        req = build_request(task, model=model, seed=i)
        native = await native_surface.generate(req, think="off")
        prod = await production_surface.generate(req, think="off")
        if native.content != prod.content or is_format_clean(native.content) != is_format_clean(
            prod.content
        ):
            diverged += 1
    return diverged / samples if samples else 0.0
