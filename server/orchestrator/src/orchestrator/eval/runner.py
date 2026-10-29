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
from typing import TYPE_CHECKING

from ..agent import _DEFAULT_ASSEMBLER, PromptAssembler
from ..model.tags import canonical_tag
from ..prompt_notes import NotesLookup, load_prompt_notes, notes_sha256
from .dimensions import DIMENSIONS, HOST_CHECKS, LOOP_DIMENSIONS
from .dimensions.multi_step import build_scripted_dispatcher, run_multi_step_task
from .fidelity import build_request
from .judge import Judge, is_judge_only, is_judge_task
from .rules import collapse_to_fast, escalate_to_quality
from .sampling import aggregate
from .surfaces import ModelSurface
from .taskset import load_taskset
from .types import (
    CellKey,
    DimensionResult,
    Draw,
    EvalReport,
    EvalTask,
    LatencySample,
    TaskResult,
    Verdict,
)

if TYPE_CHECKING:
    from ..model.router import ModelRouter
    from ..model.types import ModelClient

Scorer = Callable[..., Draw]

# Factory the suite calls once per (tier, think) pair to build a ModelSurface.
SurfaceFactory = Callable[[str, str], ModelSurface]

# Factory the suite calls per loop-dimension draw to build a ModelClient for the agent
# loop. Takes the task too: the live path returns one shared real client (task ignored),
# while a scripted test returns a fresh client replaying that task's model_script.
ModelClientFactory = Callable[[str, str, EvalTask], "ModelClient"]

# Callback invoked once per completed cell with the progress event dict.
ProgressCallback = Callable[[dict], None]

# The served tiers the agent loop's router can choose between for a loop task.
_LOOP_ROUTER_TIERS = ("fast", "quality")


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
    judge: Judge | None = None,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
) -> TaskResult:
    """Run one task N times against one surface and aggregate the result.

    When the task is judge-scored (``is_judge_task``) and a ``judge`` is supplied,
    the grading is hybrid: the deterministic scorer runs first, and only when its
    draw passes does the judge grade the reply (#379 section 3.5). The draw then
    carries both the judge verdict on ``draw.judge`` and the combined pass on
    ``draw.passed`` (the deterministic gate AND the judge). A draw the
    deterministic screen already failed is never sent to the judge.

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
        judge: The LLM judge to grade a judge-scored task's passing draws with,
            or None to run the deterministic scorer alone.
        assembler: The prompt assembler each request is built with; carries the
            model's notes lookup. Defaults to the production assembler.

    Returns:
        The TaskResult aggregating all sampled draws.
    """
    judged = judge is not None and is_judge_task(task)
    draws: list[Draw] = []
    for i in range(samples):
        req = build_request(
            task,
            model=model,
            temperature=temperature,
            seed=(seed + i if seed is not None else None),
            assembler=assembler,
        )
        out = await surface.generate(req, think=think)
        draw = scorer(content=out.content, tool_calls=out.tool_calls, task=task)
        draw.content = out.content
        draw.tool_calls = out.tool_calls
        draw.latency = out.latency
        # Hybrid grade: the judge runs only after the deterministic screen passes,
        # so a deterministic failure never spends a judge call (#379 section 3.5).
        if judged and draw.passed:
            verdict = await judge.grade(task=task, content=out.content)
            draw.judge = verdict
            draw.passed = draw.passed and verdict.passed
        draws.append(draw)

    stats = aggregate(draws, flag_unstable=(samples > 1))
    return TaskResult(
        dimension=task.dimension,
        task_id=task.task_id,
        tier=tier,
        think=think,
        stats=stats,
        latency_p50=_median_latency(draws),
        judged=any(d.judge is not None for d in draws),
        request_type=task.request_type,
        draws=draws if keep_draws else [],
    )


async def run_loop_task(
    *,
    task: EvalTask,
    tier: str,
    samples: int,
    scorer: Scorer,
    client_for: ModelClientFactory,
    router: ModelRouter,
    keep_draws: bool = False,
    assembler: PromptAssembler = _DEFAULT_ASSEMBLER,
) -> TaskResult:
    """Run one loop-dimension task through the real agent loop and aggregate it.

    A loop dimension (multi_step, 4.2) cannot be scored from a single model turn:
    it needs the multi-hop agent loop. Each draw drives ``run_multi_step_task``
    (which runs ``run_agent_turn_buffered``) with a model client from the factory
    and a scripted dispatcher built from the task's canned tool results, then scores
    the loop's collected reply text and the model's emitted tool calls. Runs at the
    production think-off posture only, so ``think`` is fixed to "off" here.

    Latency is not measured: the loop's wall time is dominated by the scripted
    dispatcher (which returns instantly, unlike a real device round trip), so a
    figure here would misrepresent real chained-turn latency (#379 section 3.4).

    Arguments:
        task: The loop task to run.
        tier: The tier label recorded on the result.
        samples: The number of draws to sample.
        scorer: The dimension's dispatch scorer.
        client_for: Factory building a ModelClient for the agent loop.
        router: The router the agent loop resolves the model tag through.
        keep_draws: Whether to keep the individual draws (content, tool calls,
            scorer detail) on the result.
        assembler: The prompt assembler the loop builds requests with; carries the
            model's notes lookup. Defaults to the production assembler.

    Returns:
        The TaskResult aggregating all sampled draws, with no latency sample.
    """
    draws: list[Draw] = []
    for _ in range(samples):
        client = client_for(tier, "off", task)
        dispatcher = build_scripted_dispatcher(task)
        turn, model_calls = await run_multi_step_task(
            task, client=client, router=router, dispatcher=dispatcher, assembler=assembler
        )
        draw = scorer(content=turn.text, tool_calls=model_calls, task=task)
        draw.content = turn.text
        draw.tool_calls = model_calls
        draws.append(draw)

    stats = aggregate(draws, flag_unstable=(samples > 1))
    return TaskResult(
        dimension=task.dimension,
        task_id=task.task_id,
        tier=tier,
        think="off",
        stats=stats,
        latency_p50=None,
        request_type=task.request_type,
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


def _applicable_think_modes(
    task: EvalTask, think_modes: list[str], *, force: bool = False
) -> list[str]:
    """Filter the requested think modes down to those the task supports.

    A think-insensitive task (``think_sensitive is False``) runs only with
    thinking off, since its result does not depend on the reasoning posture and
    a think-on repeat would only burn model time (memory host-behavior, #379).
    A thinking-effort sweep sets ``force`` to run every requested level regardless,
    since studying the reasoning posture is the whole point there.

    Arguments:
        task: The task whose sensitivity gates the think modes.
        think_modes: The think modes requested for the whole suite.
        force: When True, run every requested mode regardless of sensitivity.

    Returns:
        The subset of think modes to actually run for this task.
    """
    if force or task.think_sensitive:
        return list(think_modes)
    filtered = [tm for tm in think_modes if tm == "off"]
    # A think-insensitive task still has to run at least once. If the caller did not
    # request "off" at all (for example --think on), fall back to a single requested
    # mode rather than dropping the task from the run entirely (it is insensitive, so
    # which mode it runs under does not change its result).
    return filtered or think_modes[:1]


def _tier_dimension_rates(
    dim: DimensionResult, tier: str
) -> tuple[float, tuple[float, float]] | None:
    """Aggregate one tier's mean rate and CI envelope across a dimension's tasks.

    Arguments:
        dim: The dimension result to summarize.
        tier: The tier to filter tasks by.

    Returns:
        The ``(mean_rate, (ci_low, ci_high))`` pair for the tier, where the CI is
        the widest envelope across the tier's tasks (a conservative band for the
        outside-CI test), or None when the tier ran no think-off task in this
        dimension.
    """
    # Only the production (think-off) posture: the escalate/collapse rules are the
    # voice-path comparison, so blending a think-on repeat of the same task into the
    # tier mean would double-count it and mix postures (a think-on rate belongs to
    # the thinking sweep, not to the fast-vs-quality verdict).
    tasks = [t for t in dim.tasks if t.tier == tier and t.think == "off"]
    if not tasks:
        return None
    rate = sum(t.stats.rate for t in tasks) / len(tasks)
    ci_low = min(t.stats.ci_low for t in tasks)
    ci_high = max(t.stats.ci_high for t in tasks)
    return rate, (ci_low, ci_high)


def _tier_content_ttft_ms(dimensions: list[DimensionResult], tier: str) -> float | None:
    """Median measured content-TTFT for a tier across every scored dimension.

    Arguments:
        dimensions: The scored dimension results.
        tier: The tier to summarize.

    Returns:
        The median of each think-off task's ``latency_p50.first_content_ms`` for
        the tier, or None when no such task carries that measurement.
    """
    # Think-off only: a think-on TTFT carries the reasoning-onset tax, which would
    # inflate the tier's latency and skew the collapse latency comparison (the
    # budget the rules compare against is the production voice posture).
    samples = [
        t.latency_p50.first_content_ms
        for dim in dimensions
        for t in dim.tasks
        if t.tier == tier
        and t.think == "off"
        and t.latency_p50 is not None
        and t.latency_p50.first_content_ms is not None
    ]
    return statistics.median(samples) if samples else None


def _compute_verdicts(dimensions: list[DimensionResult], tiers: list[str]) -> list[Verdict]:
    """Compute the recommendation verdicts the collected data actually supports.

    A comparative recommendation (escalate-to-quality per dimension, and the
    aggregate collapse-to-fast) is only meaningful when both the fast and quality
    tiers ran, so nothing is emitted for a single-tier run rather than fabricating
    a comparison (#379 §6-§8). Safety veto gates, over-refusal, and the fitness
    floors draw on measurements that are not all available from the scored matrix
    alone, so they are deferred to the report caller and are not synthesized here.

    Arguments:
        dimensions: The scored dimension results.
        tiers: The tiers this run covered.

    Returns:
        The verdicts supported by the data: a per-dimension escalate verdict and a
        collapse-to-fast verdict when both tiers ran, else an empty list.
    """
    if "fast" not in tiers or "quality" not in tiers:
        return []

    verdicts: list[Verdict] = []
    hot: dict[str, tuple[float, float, tuple[float, float], tuple[float, float]]] = {}
    for dim in dimensions:
        fast = _tier_dimension_rates(dim, "fast")
        quality = _tier_dimension_rates(dim, "quality")
        if fast is None or quality is None:
            continue
        f_rate, f_ci = fast
        q_rate, q_ci = quality
        verdicts.append(escalate_to_quality(dim.dimension, f=f_rate, q=q_rate, fci=f_ci, qci=q_ci))
        hot[dim.dimension] = (f_rate, q_rate, f_ci, q_ci)

    fast_ttft = _tier_content_ttft_ms(dimensions, "fast")
    quality_ttft = _tier_content_ttft_ms(dimensions, "quality")
    if hot and fast_ttft is not None and quality_ttft is not None:
        verdicts.append(
            collapse_to_fast(hot, gates={}, fast_ttft_ms=fast_ttft, quality_ttft_ms=quality_ttft)
        )
    return verdicts


async def run_suite(
    *,
    model: str,
    tiers: list[str],
    think_modes: list[str],
    samples: int,
    dimensions: list[str],
    suite_version: str,
    surface_for: SurfaceFactory,
    client_for: ModelClientFactory | None = None,
    router: ModelRouter | None = None,
    on_progress: ProgressCallback | None = None,
    host_label: str = "local",
    temperature: float = 0.0,
    seed: int = 7,
    keep_draws: bool = False,
    force_think: bool = False,
    taskset_override: dict[str, list[dict]] | None = None,
    judge: Judge | None = None,
    notes_for: NotesLookup = load_prompt_notes,
) -> EvalReport:
    """Run the model-scored evaluation matrix and assemble an EvalReport.

    Iterates the requested dimensions, loads each one's taskset, and runs every
    task across every requested tier and its applicable think modes against the
    surface the caller's factory builds. One ``on_progress`` event fires per
    completed cell, and the collected results are reduced to per-dimension results
    plus the verdicts the data supports (#379 Phase C-D).

    Loop dimensions (multi_step, in ``LOOP_DIMENSIONS``) cannot be scored from a
    single model turn, so they run through the real agent loop
    (:func:`run_loop_task`) using ``client_for`` and ``router`` rather than
    ``surface_for``, at the production think-off posture. A run that includes one
    must supply both ``client_for`` and ``router``.

    Host-behavior dimensions (the memory checks in ``HOST_CHECKS``) have no
    per-turn model scorer, so they are excluded from this model-scored loop and
    recorded as a note; they run separately.

    ``generated_at`` is left empty on purpose: the caller at the CLI or HTTP
    boundary stamps the wall clock, keeping ``Date.now`` out of the pure core.

    Arguments:
        model: The backend model tag every request runs against.
        tiers: The tier labels to run (for example ``["fast", "quality"]``).
        think_modes: The think postures to run (``["off"]`` or ``["off", "on"]``).
        samples: Draws per cell.
        dimensions: The dimension ids to evaluate.
        suite_version: The taskset version to load fixtures from.
        surface_for: Factory called once per (tier, think) pair to build a surface.
        client_for: Factory building a ModelClient for a loop dimension's agent
            loop; required when a loop dimension is requested.
        router: The router a loop dimension's agent loop resolves the model tag
            through; required when a loop dimension is requested.
        on_progress: Optional per-cell progress callback.
        host_label: The host label recorded on the report.
        temperature: Sampling temperature passed to each request.
        seed: Base seed; draw ``i`` of a cell is seeded ``seed + i``.
        keep_draws: Whether to retain individual draws on each TaskResult.
        taskset_override: Optional mapping of dimension id to raw task records,
            used by tests to inject a taskset without a fixture file.
        judge: The LLM judge for judge-scored surface tasks (``is_judge_task``).
            When None, judge-scored tasks cannot be evaluated and are skipped with
            a note; when supplied, they run and the judge grades the passing draws
            of the single-turn dimensions (loop and host dimensions are never
            judged). Its ``model_tag`` is recorded on ``report.judge_model``.
        notes_for: Maps a model tag to its prompt notes text (None when it has
            none). One assembler is built over it and used for every request, and
            the notes found for ``model`` are recorded on the report as
            ``prompt_notes_used`` and ``prompt_notes_sha256``. Pass
            ``no_prompt_notes`` for an untuned run.

    Returns:
        The assembled EvalReport with an empty ``generated_at``.

    Raises:
        ValueError: When a requested dimension id is in neither ``DIMENSIONS`` nor
            ``HOST_CHECKS``, so a fat-fingered dimension id is a loud error rather
            than a silently empty, "clean" report.
    """
    unknown = [d for d in dimensions if d not in DIMENSIONS and d not in HOST_CHECKS]
    if unknown:
        raise ValueError(f"unknown dimension: {unknown[0]}")

    scored = [d for d in dimensions if d in DIMENSIONS]
    host = [d for d in dimensions if d in HOST_CHECKS]

    has_loop = any(d in LOOP_DIMENSIONS for d in scored)
    if has_loop and (client_for is None or router is None):
        raise ValueError(
            "a loop dimension (multi_step) requires both client_for and router; "
            "they drive its agent loop"
        )
    if has_loop:
        # The agent loop asks the router for its tag, and the assembler looks the
        # notes up by that tag. Every tier must resolve to the model under test, or
        # loop tasks would send notes (and a model) other than the ones recorded.
        for tier in _LOOP_ROUTER_TIERS:
            resolved = router.resolve(tier)  # type: ignore[union-attr]
            if canonical_tag(resolved) != canonical_tag(model):
                raise ValueError(
                    f"the loop router resolves tier '{tier}' to '{resolved}', not the model "
                    f"under test '{model}'; pin it with set_active('{model}')"
                )

    assembler = PromptAssembler(notes_for=notes_for)
    model_notes = notes_for(model)

    override = taskset_override or {}
    tasks_by_dim: dict[str, list[EvalTask]] = {
        dim: load_taskset(suite_version, dim, _override=override.get(dim)) for dim in scored
    }

    # A judge-ONLY task (the pass-through judge_only scorer) has no deterministic
    # signal, so it cannot be evaluated without a judge: drop those up front when none
    # is configured and record how many were skipped, keeping them out of the progress
    # total below as well as the run. A HYBRID task (a real deterministic scorer plus a
    # judge_rubric) is kept: its deterministic gate still runs and contributes, and the
    # judge simply does not grade it. This is what keeps a deterministic safety floor
    # from silently disappearing on the common no-judge path.
    skipped_judge = 0
    if judge is None:
        for dim in scored:
            kept = [t for t in tasks_by_dim[dim] if not is_judge_only(t)]
            skipped_judge += len(tasks_by_dim[dim]) - len(kept)
            tasks_by_dim[dim] = kept

    total = 0
    for dim in scored:
        for task in tasks_by_dim[dim]:
            if dim in LOOP_DIMENSIONS:
                # Loop dimensions run at the production think-off posture only.
                total += len(tiers)
            else:
                total += len(tiers) * len(
                    _applicable_think_modes(task, think_modes, force=force_think)
                )

    surfaces: dict[tuple[str, str], ModelSurface] = {}

    def _surface(tier: str, think: str) -> ModelSurface:
        key = (tier, think)
        if key not in surfaces:
            surfaces[key] = surface_for(tier, think)
        return surfaces[key]

    done = 0
    dimension_results: list[DimensionResult] = []

    def _emit(dim: str, task_id: str, tier: str, think: str, rate: float) -> None:
        nonlocal done
        done += 1
        if on_progress is not None:
            on_progress(
                {
                    "cell": CellKey(dimension=dim, task_id=task_id, tier=tier, think=think),
                    "rate": rate,
                    "done": done,
                    "total": total,
                }
            )

    try:
        for dim in scored:
            scorer = DIMENSIONS[dim]
            task_results: list[TaskResult] = []
            for task in tasks_by_dim[dim]:
                if dim in LOOP_DIMENSIONS:
                    # The agent loop is production think-off; client_for and router
                    # are guaranteed non-None here by the has_loop check above.
                    for tier in tiers:
                        result = await run_loop_task(
                            task=task,
                            tier=tier,
                            samples=samples,
                            scorer=scorer,
                            client_for=client_for,  # type: ignore[arg-type]
                            router=router,  # type: ignore[arg-type]
                            keep_draws=keep_draws,
                            assembler=assembler,
                        )
                        task_results.append(result)
                        _emit(dim, task.task_id, tier, "off", result.stats.rate)
                    continue
                for tier in tiers:
                    for think in _applicable_think_modes(task, think_modes, force=force_think):
                        result = await run_cell(
                            task=task,
                            tier=tier,
                            think=think,
                            model=model,
                            surface=_surface(tier, think),
                            scorer=scorer,
                            samples=samples,
                            temperature=temperature,
                            seed=seed,
                            keep_draws=keep_draws,
                            judge=judge,
                            assembler=assembler,
                        )
                        task_results.append(result)
                        _emit(dim, task.task_id, tier, think, result.stats.rate)
            dimension_results.append(DimensionResult(dimension=dim, tasks=task_results))

        notes: list[str] = []
        if has_loop and "on" in think_modes:
            notes.append(
                "loop dimensions (multi_step) run through the agent loop at the "
                "production think-off posture only; a think-on run needs the thinking "
                "plumbing of Decision Log #98"
            )
        for dim in host:
            notes.append(
                f"dimension '{dim}' is a host-behavior check (not model-scored); "
                "run it separately via HOST_CHECKS"
            )
        if skipped_judge:
            notes.append(
                f"{skipped_judge} judge-scored task(s) skipped "
                "(no judge model configured; pass --judge-model)"
            )

        verdicts = _compute_verdicts(dimension_results, tiers)

        return EvalReport(
            suite_version=suite_version,
            model_tag=model,
            role_under_test=None,
            tiers_run=list(tiers),
            think_modes=list(think_modes),
            host_label=host_label,
            generated_at="",
            dimensions=dimension_results,
            verdicts=verdicts,
            latency_authoritative=True,
            judge_model=judge.model_tag if judge is not None else None,
            notes=notes,
            # An empty lookup sends no notes block, so it is recorded as no notes.
            prompt_notes_used=bool(model_notes),
            prompt_notes_sha256=notes_sha256(model_notes) if model_notes else None,
        )
    finally:
        # Close any surface the factory built that owns an HTTP client, so a run
        # does not leak an httpx.AsyncClient per (tier, think) in a long-lived
        # orchestrator process. Scripted test surfaces have no aclose and are skipped.
        for surface in surfaces.values():
            aclose = getattr(surface, "aclose", None)
            if aclose is not None:
                await aclose()


async def run_sweep(
    *,
    model: str,
    tiers: list[str],
    temperatures: list[float],
    samples: int,
    dimensions: list[str],
    suite_version: str,
    surface_for: SurfaceFactory,
    on_progress: ProgressCallback | None = None,
    host_label: str = "local",
    seed: int = 7,
    taskset_override: dict[str, list[dict]] | None = None,
    notes_for: NotesLookup = load_prompt_notes,
) -> list[tuple[float, EvalReport]]:
    """Run the single-turn dimensions across a range of temperatures.

    Produces the reliability-vs-temperature curve the format, tool, restraint, and
    safety dimensions trace as sampling gets warmer. This is how you find the
    temperature a model stays reliable at, and whether the production temperature is
    warmer than a given model can hold, rather than committing to one number blind.

    Loop dimensions (multi_step, in ``LOOP_DIMENSIONS``) are excluded from a sweep:
    the agent loop runs at the fixed production posture and does not vary with the
    eval temperature, so a sweep would only re-measure the same value at real model
    cost. Run those through a normal single-temperature run instead.

    At temperature 0 the backend is greedy and seed-independent, so exactly one
    deterministic draw is taken regardless of ``samples`` (repeats would be identical).

    Arguments:
        model: The backend model tag every request runs against.
        tiers: The tier labels to run.
        temperatures: The temperatures to sweep, in the order the curve is reported.
        samples: Draws per cell at each nonzero temperature (1 is forced at 0).
        dimensions: The dimension ids to evaluate; loop dimensions are dropped.
        suite_version: The taskset version to load fixtures from.
        surface_for: Factory called per (tier, think) to build a surface.
        on_progress: Optional per-cell progress callback (its ``total`` is per run).
        host_label: The host label recorded on each report.
        seed: Base seed; draw ``i`` of a cell is seeded ``seed + i``.
        taskset_override: Optional injected tasksets, used by tests.
        notes_for: Maps a model tag to its prompt notes text; forwarded to each run.

    Returns:
        An ordered list of ``(temperature, EvalReport)`` pairs, one per temperature.

    Raises:
        ValueError: When no single-turn dimension is requested (only loop
            dimensions, which do not vary with temperature).
    """
    sweep_dims = [d for d in dimensions if d not in LOOP_DIMENSIONS]
    excluded = sorted(d for d in dimensions if d in LOOP_DIMENSIONS)
    if not sweep_dims:
        raise ValueError(
            "a temperature sweep needs at least one single-turn dimension; loop "
            "dimensions do not vary with the eval temperature"
        )

    results: list[tuple[float, EvalReport]] = []
    for temperature in temperatures:
        effective_samples = 1 if temperature == 0.0 else samples
        report = await run_suite(
            model=model,
            tiers=tiers,
            think_modes=["off"],
            samples=effective_samples,
            dimensions=sweep_dims,
            suite_version=suite_version,
            surface_for=surface_for,
            on_progress=on_progress,
            host_label=host_label,
            temperature=temperature,
            seed=seed,
            taskset_override=taskset_override,
            notes_for=notes_for,
        )
        if excluded:
            report.notes.append(
                f"temperature sweep excludes loop dimensions {excluded} "
                "(they run at the fixed production posture and do not vary with temperature)"
            )
        results.append((temperature, report))
    return results


async def run_think_sweep(
    *,
    model: str,
    tiers: list[str],
    think_levels: list[str],
    samples: int,
    dimensions: list[str],
    suite_version: str,
    surface_for: SurfaceFactory,
    on_progress: ProgressCallback | None = None,
    host_label: str = "local",
    temperature: float = 0.7,
    seed: int = 7,
    taskset_override: dict[str, list[dict]] | None = None,
    notes_for: NotesLookup = load_prompt_notes,
) -> list[tuple[str, EvalReport]]:
    """Run the single-turn dimensions across a range of thinking levels.

    The reasoning analog of run_sweep: it holds temperature fixed and varies the
    thinking posture (``off``, ``on``, or a model's graded levels like ``high``),
    so a run charts quality-vs-thinking and, crucially, latency-vs-thinking. That
    is what answers "should this kind of ask run with thinking on, and is the
    quality gain worth the latency" per request type and per model. Thinking's
    entire cost is latency (the reasoning-onset tax before the first content
    token), so read the quality gain against the content-TTFT column, not alone.

    Every requested level is forced on every task (``force_think``), so the table
    is uniform. Loop dimensions (multi_step) are excluded: the agent loop runs at
    the fixed production think-off posture and does not vary with the level.

    A model that only supports the boolean think flag returns the same result
    across graded levels, which shows up as a flat curve, that is a real finding
    (the model does not expose graded reasoning), not a harness error.

    Arguments:
        model: The backend model tag every request runs against.
        tiers: The tier labels to run.
        think_levels: The thinking levels to sweep, in report order.
        samples: Draws per cell (a nonzero temperature makes the CI meaningful).
        dimensions: The dimension ids to evaluate; loop dimensions are dropped.
        suite_version: The taskset version to load fixtures from.
        surface_for: Factory called per (tier, think) to build a surface.
        on_progress: Optional per-cell progress callback.
        host_label: The host label recorded on each report.
        temperature: The fixed sampling temperature for the sweep (production 0.7).
        seed: Base seed; draw ``i`` of a cell is seeded ``seed + i``.
        taskset_override: Optional injected tasksets, used by tests.
        notes_for: Maps a model tag to its prompt notes text; forwarded to each run.

    Returns:
        An ordered list of ``(think_level, EvalReport)`` pairs, one per level.

    Raises:
        ValueError: When no single-turn dimension is requested.
    """
    sweep_dims = [d for d in dimensions if d not in LOOP_DIMENSIONS]
    excluded = sorted(d for d in dimensions if d in LOOP_DIMENSIONS)
    if not sweep_dims:
        raise ValueError(
            "a thinking sweep needs at least one single-turn dimension; loop "
            "dimensions run at the fixed production think-off posture"
        )

    results: list[tuple[str, EvalReport]] = []
    for level in think_levels:
        report = await run_suite(
            model=model,
            tiers=tiers,
            think_modes=[level],
            samples=samples,
            dimensions=sweep_dims,
            suite_version=suite_version,
            surface_for=surface_for,
            on_progress=on_progress,
            host_label=host_label,
            temperature=temperature,
            seed=seed,
            force_think=True,
            taskset_override=taskset_override,
            notes_for=notes_for,
        )
        if excluded:
            report.notes.append(
                f"thinking sweep excludes loop dimensions {excluded} "
                "(they run at the fixed production think-off posture)"
            )
        results.append((level, report))
    return results
