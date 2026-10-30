# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The ``sotto-eval`` command-line entry point (#379).

Runs the model-fitness suite against a live Ollama-compatible backend and prints
a scorecard (or JSON), optionally writing a packaged baseline artifact. The clock
is read here at the boundary and stamped onto the report; the pure core
(``run_suite``) never reads it.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from ..config import DEFAULT_OLLAMA_HOST
from ..model.backends.ollama import OllamaModelClient
from ..model.router import ModelRouter
from ..prompt_notes import (
    NotesLookup,
    fixed_prompt_notes,
    load_prompt_notes,
    no_prompt_notes,
    validate_notes,
)
from . import SUITE_VERSION
from .baseline import from_json, sanitize_tag, to_json
from .compare import ModelMeta, compare_models, render_comparison
from .comparison_build import (
    DEFAULT_MODELS_PATH,
    PINNED_ENGINE,
    ModelInfo,
    load_model_info,
    resolve_engine,
)
from .dimensions import DIMENSIONS, LOOP_DIMENSIONS
from .judge import ModelJudge, assert_judge_distinct
from .report import render_scorecard, render_sweep, render_think_sweep
from .runner import run_suite, run_sweep, run_think_sweep
from .surfaces import NativeChatSurface
from .types import EvalReport

# The full model-scored dimension matrix the CLI runs when none are named, derived
# from the DIMENSIONS registry so a dimension added there is picked up here with no
# separate edit. Sorted for stable, reproducible output. The memory host-behavior
# dimension is deliberately excluded: it has no per-turn model scorer and is not run
# through the surface loop (see run_suite); it lives in HOST_CHECKS instead.
DEFAULT_DIMENSIONS = tuple(sorted(DIMENSIONS))


def _positive_int(raw: str) -> int:
    """Parse an argparse value as a strictly positive integer.

    Arguments:
        raw: The raw command-line argument text.

    Returns:
        The parsed integer.

    Raises:
        argparse.ArgumentTypeError: When the value does not parse as an int, or
            parses to zero or a negative number (a run with no draws produces a
            silent, all-zero report rather than a legible error).
    """
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {raw!r}") from exc
    if value < 1:
        raise argparse.ArgumentTypeError(f"--samples must be at least 1, got {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Build the ``sotto-eval`` argument parser.

    Returns:
        The configured parser.
    """
    parser = argparse.ArgumentParser(
        prog="sotto-eval",
        description="Run the Sotto model-fitness evaluation suite (#379).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Backend model tag to evaluate (required unless --compare is used).",
    )
    parser.add_argument(
        "--compare",
        nargs="+",
        default=None,
        help=(
            "Compare mode: rank several saved report/baseline JSON files and recommend "
            "one model to run by the evaluations page's rule (verdict.choose_recommended). "
            "No --model needed."
        ),
    )
    parser.add_argument(
        "--meta",
        default=None,
        help=(
            "Optional JSON file for --compare mapping model tag to card/hardware facts "
            '{"multimodal": bool, "cold_load_ms": number, "energy_per_turn_j": number}.'
        ),
    )
    parser.add_argument(
        "--require-multimodal",
        action="store_true",
        help="In --compare mode, only consider models that accept image input.",
    )
    parser.add_argument(
        "--models",
        type=Path,
        default=None,
        help=(
            "In --compare mode, the models.json that supplies the engine version a "
            f"report's host label does not name (default: {DEFAULT_MODELS_PATH} when "
            "it exists)."
        ),
    )
    parser.add_argument(
        "--pinned-engine",
        default=PINNED_ENGINE,
        help=(
            "In --compare mode, the ollama version a recommendation must be measured on "
            f"(default: {PINNED_ENGINE})."
        ),
    )
    parser.add_argument(
        "--tiers",
        nargs="+",
        default=["fast", "quality"],
        help="Tier labels to run (default: fast quality).",
    )
    parser.add_argument(
        "--think",
        dest="think_modes",
        nargs="+",
        default=["off"],
        choices=["off", "on"],
        help="Think postures to run (default: off).",
    )
    parser.add_argument(
        "--samples", type=_positive_int, default=8, help="Draws per cell (default: 8)."
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.7,
        help=(
            "Sampling temperature (default: 0.7, matching production). The N draws per "
            "cell are meaningful only at a nonzero temperature; at 0 the backend is greedy "
            "and every draw is identical, so pair --temperature 0 with --samples 1 for a "
            "deterministic single-draw run."
        ),
    )
    parser.add_argument(
        "--temperatures",
        nargs="+",
        type=float,
        default=None,
        help=(
            "Run a temperature sweep instead of one run: evaluate the single-turn "
            "dimensions at each temperature and print the reliability-vs-temperature "
            "curve (for example --temperatures 0.0 0.3 0.7). Overrides --temperature. "
            "Loop dimensions (multi_step) are excluded; --emit-baseline is not allowed."
        ),
    )
    parser.add_argument(
        "--think-levels",
        nargs="+",
        default=None,
        help=(
            "Run a thinking-effort sweep instead of one run: evaluate the single-turn "
            "dimensions at each thinking level and print quality-and-latency per level, "
            "broken down by request type (for example --think-levels off on, or for a "
            "model with graded reasoning --think-levels off low medium high). Loop "
            "dimensions are excluded; --emit-baseline is not allowed."
        ),
    )
    parser.add_argument("--seed", type=int, default=7, help="Base sampling seed (default: 7).")
    notes = parser.add_mutually_exclusive_group()
    notes.add_argument(
        "--no-prompt-notes",
        action="store_true",
        help=(
            "Run without the per-model prompt notes (the untuned side of a paired run). "
            "Default: the shipped notes for --model, if any."
        ),
    )
    notes.add_argument(
        "--prompt-notes-file",
        default=None,
        metavar="PATH",
        help=(
            "Run with the notes in this file in place of the shipped notes (a tuning "
            "candidate). The file is validated against the shipped-notes rules first."
        ),
    )
    parser.add_argument(
        "--taskset",
        default=SUITE_VERSION,
        help=(
            f"Task-set directory to load (default: {SUITE_VERSION}). A non-default "
            "taskset is for tuning and cannot be combined with --emit-baseline."
        ),
    )
    parser.add_argument(
        "--keep-draws",
        action="store_true",
        help="Keep every draw's reply on the report (needed to read failures while tuning).",
    )
    parser.add_argument(
        "--judge-model",
        default=None,
        help=(
            "Enable LLM-judge grading of judge-scored tasks using this backend tag "
            "(must differ from --model). Without it, judge-scored tasks are skipped."
        ),
    )
    parser.add_argument(
        "--dimensions",
        nargs="+",
        default=list(DEFAULT_DIMENSIONS),
        help="Dimensions to evaluate (default: the full model-scored matrix).",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit the report as JSON instead of a scorecard."
    )
    parser.add_argument(
        "--emit-baseline",
        action="store_true",
        help="Write the report as a baseline artifact under --baseline-dir.",
    )
    parser.add_argument(
        "--baseline-dir",
        default="eval/baselines",
        help="Directory baseline artifacts are written under (default: eval/baselines).",
    )
    parser.add_argument(
        "--host-label", default="local", help="Host label recorded on the report (default: local)."
    )
    parser.add_argument(
        "--ollama-host",
        default=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
        help="Ollama-compatible backend base URL (default: $OLLAMA_HOST).",
    )
    parser.add_argument(
        "--judge-ollama-host",
        default=None,
        help=(
            "Backend base URL for the judge model, when it must run on a different "
            "engine than the model under test (default: --ollama-host). Needed when "
            "the judge and the model under test require incompatible engine builds, "
            "e.g. a Gemma judge on an engine where think:false works while the model "
            "under test needs a newer engine (ollama/ollama#17823)."
        ),
    )
    return parser


def notes_lookup_from_args(args: argparse.Namespace) -> NotesLookup:
    """Pick the prompt-notes lookup the parsed flags ask for.

    Arguments:
        args: The parsed CLI arguments.

    Returns:
        ``no_prompt_notes`` for ``--no-prompt-notes``; a lookup returning the file's
        text for ``--prompt-notes-file``; otherwise the shipped lookup.

    Raises:
        SystemExit: When ``--prompt-notes-file`` is unreadable or fails
            ``validate_notes``, listing every problem.
    """
    if args.no_prompt_notes:
        return no_prompt_notes
    if args.prompt_notes_file is None:
        return load_prompt_notes
    try:
        text = Path(args.prompt_notes_file).read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"--prompt-notes-file cannot be read: {exc}") from exc
    problems = validate_notes(text)
    if problems:
        listed = "\n".join(f"  - {problem}" for problem in problems)
        raise SystemExit(f"--prompt-notes-file {args.prompt_notes_file} is not valid:\n{listed}")
    return fixed_prompt_notes(text)


def _write_baseline(report: EvalReport, baseline_dir: str) -> Path:
    """Write a report as a packaged baseline artifact and return its path.

    A baseline file is a reference-host figure, not an authoritative local
    measurement, so the written copy always carries ``latency_authoritative =
    False`` regardless of what the live run measured; the report passed in
    (also used for the stdout scorecard/JSON, which correctly reports the
    local run as authoritative) is left untouched.

    Arguments:
        report: The stamped report to serialize.
        baseline_dir: The root directory baselines are written under.

    Returns:
        The path the baseline was written to.
    """
    baseline_report = dataclasses.replace(report, latency_authoritative=False)
    out_dir = Path(baseline_dir) / baseline_report.suite_version
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{sanitize_tag(baseline_report.model_tag)}.json"
    path.write_text(to_json(baseline_report))
    return path


def _run_sweep(args: argparse.Namespace, factory, notes_for: NotesLookup) -> list:  # type: ignore[no-untyped-def]
    """Run a temperature sweep for parsed arguments and print the curve.

    Arguments:
        args: The parsed CLI arguments (``args.temperatures`` is the sweep).
        factory: The surface factory single-turn dimensions run against.
        notes_for: The prompt-notes lookup the sweep scores with.

    Returns:
        The ordered ``(temperature, EvalReport)`` pairs from run_sweep.

    Raises:
        SystemExit: When ``--emit-baseline`` is combined with a sweep, since a sweep
            is an analysis curve, not a single-temperature baseline artifact.
    """
    if args.emit_baseline:
        raise SystemExit(
            "--emit-baseline cannot be combined with --temperatures "
            "(a sweep is an analysis curve, not a single-temperature baseline)"
        )
    sweep = asyncio.run(
        run_sweep(
            model=args.model,
            tiers=args.tiers,
            temperatures=args.temperatures,
            samples=args.samples,
            dimensions=args.dimensions,
            suite_version=args.taskset,
            surface_for=factory,
            host_label=args.host_label,
            notes_for=notes_for,
            seed=args.seed,
        )
    )
    stamp = datetime.now(UTC).isoformat()
    for _temperature, report in sweep:
        report.generated_at = stamp
    if args.json:
        print(
            json.dumps(
                [{"temperature": t, "report": dataclasses.asdict(r)} for t, r in sweep],
                indent=2,
            )
        )
    else:
        print(render_sweep(sweep))
    return sweep


def _run_compare(args: argparse.Namespace) -> None:
    """Load saved reports/baselines, compare them, and print the recommendation.

    The recommendation is ``verdict.choose_recommended`` over the reports, with each
    report's engine read from its host label or from ``models.json``, so it is the
    model the evaluations page names for the same reports.

    Arguments:
        args: The parsed CLI arguments (``args.compare`` lists the JSON files).
    """
    reports = [from_json(Path(p).read_text()) for p in args.compare]
    meta: dict[str, ModelMeta] = {}
    if args.meta:
        raw = json.loads(Path(args.meta).read_text())
        for tag, facts in raw.items():
            meta[tag] = ModelMeta(
                multimodal=bool(facts.get("multimodal", False)),
                cold_load_ms=facts.get("cold_load_ms"),
                energy_per_turn_j=facts.get("energy_per_turn_j"),
            )
    info: dict[str, ModelInfo] = {}
    if args.models is not None:
        info = load_model_info(args.models)
    elif DEFAULT_MODELS_PATH.is_file():
        info = load_model_info(DEFAULT_MODELS_PATH)
    engines = {r.model_tag: resolve_engine(r, info.get(r.model_tag)) for r in reports}
    comparison = compare_models(
        reports,
        engines=engines,
        pinned_engine=args.pinned_engine,
        meta=meta,
        require_multimodal=args.require_multimodal,
    )
    if args.json:
        print(json.dumps(dataclasses.asdict(comparison), indent=2))
    else:
        print(render_comparison(comparison))


def _run_think_sweep(args: argparse.Namespace, factory, notes_for: NotesLookup) -> list:  # type: ignore[no-untyped-def]
    """Run a thinking-effort sweep for parsed arguments and print the curve.

    Arguments:
        args: The parsed CLI arguments (``args.think_levels`` is the sweep).
        factory: The surface factory single-turn dimensions run against.
        notes_for: The prompt-notes lookup the sweep scores with.

    Returns:
        The ordered ``(think_level, EvalReport)`` pairs from run_think_sweep.

    Raises:
        SystemExit: When ``--emit-baseline`` is combined with a sweep, since a sweep
            is an analysis curve, not a single-temperature baseline artifact.
    """
    if args.emit_baseline:
        raise SystemExit(
            "--emit-baseline cannot be combined with --think-levels "
            "(a sweep is an analysis curve, not a single-temperature baseline)"
        )
    sweep = asyncio.run(
        run_think_sweep(
            model=args.model,
            tiers=args.tiers,
            think_levels=args.think_levels,
            samples=args.samples,
            dimensions=args.dimensions,
            suite_version=args.taskset,
            surface_for=factory,
            host_label=args.host_label,
            notes_for=notes_for,
            temperature=args.temperature,
            seed=args.seed,
        )
    )
    stamp = datetime.now(UTC).isoformat()
    for _level, report in sweep:
        report.generated_at = stamp
    if args.json:
        print(
            json.dumps(
                [{"think_level": level, "report": dataclasses.asdict(r)} for level, r in sweep],
                indent=2,
            )
        )
    else:
        print(render_think_sweep(sweep))
    return sweep


def run(  # type: ignore[no-untyped-def]
    args: argparse.Namespace, *, surface_for=None, client_for=None, router=None, judge=None
) -> EvalReport | list | None:
    """Run the suite for parsed arguments, print output, and return the result.

    Builds a :class:`NativeChatSurface` per (tier, think) pair from
    ``--ollama-host`` for single-turn dimensions, and a real
    :class:`OllamaModelClient` plus a model-pinned :class:`ModelRouter` for the
    loop dimensions' agent loop, unless a ``surface_for`` / ``client_for`` /
    ``router`` is injected (tests inject scripted ones so no live model is
    needed). When ``--judge-model`` is set it also builds a :class:`ModelJudge`
    over its own :class:`OllamaModelClient` (guarded by ``assert_judge_distinct``
    so a model never grades itself), unless a ``judge`` is injected. Stamps
    ``generated_at`` at this boundary, then prints the scorecard or JSON and
    optionally writes a baseline.

    Arguments:
        args: The parsed CLI arguments.
        surface_for: Optional surface factory ``(tier, think) -> ModelSurface``
            overriding the default native surface (for tests).
        client_for: Optional model-client factory ``(tier, think, task) ->
            ModelClient`` for the loop dimensions (for tests).
        router: Optional ModelRouter for the loop dimensions (for tests).
        judge: Optional Judge overriding the default ModelJudge (for tests, so a
            live judge model is not needed).

    Returns:
        The stamped EvalReport for a single run; the ordered list of
        ``(key, EvalReport)`` pairs for a ``--temperatures`` or ``--think-levels``
        sweep; or None for ``--compare`` mode, which prints its own recommendation.
    """
    # Guard self-preference before doing any work, so an invalid pairing fails fast
    # whether or not a judge is injected for a test.
    if args.judge_model:
        assert_judge_distinct(judge_model=args.judge_model, model_under_test=args.model)

    if args.compare:
        # Compare mode reads saved reports and needs no live model.
        _run_compare(args)
        return None  # type: ignore[return-value]

    if args.model is None:
        raise SystemExit("one of --model or --compare is required")

    if args.emit_baseline and args.taskset != SUITE_VERSION:
        raise SystemExit(
            f"--emit-baseline cannot be combined with --taskset {args.taskset} "
            f"(only the {SUITE_VERSION} taskset produces a baseline; a tuning report is not one)"
        )
    if args.emit_baseline and args.prompt_notes_file is not None:
        raise SystemExit(
            "--emit-baseline cannot be combined with --prompt-notes-file "
            "(a packaged baseline must reflect the shipped notes, never a candidate)"
        )
    if args.emit_baseline and args.no_prompt_notes:
        raise SystemExit(
            "--emit-baseline cannot be combined with --no-prompt-notes "
            "(a packaged baseline must reflect the shipped notes, never their absence)"
        )
    # Validated before any model call so a bad candidate file fails fast.
    notes_for = notes_lookup_from_args(args)

    factory = surface_for
    if factory is None:

        def factory(_tier: str, _think: str) -> NativeChatSurface:
            return NativeChatSurface(args.ollama_host)

    if args.temperatures:
        # A temperature sweep is a deterministic reliability curve; it does not judge.
        return _run_sweep(args, factory, notes_for)

    if args.think_levels:
        # A thinking sweep charts quality-and-latency vs reasoning level per request type.
        return _run_think_sweep(args, factory, notes_for)

    async def _execute() -> EvalReport:
        loop_router = router
        client_factory = client_for
        owned_client: OllamaModelClient | None = None
        # A loop dimension (multi_step) drives the real agent loop and needs a model
        # client and a model-pinned router; a run without one needs neither, so only
        # build (and later close) them when one is requested, matching the endpoint.
        needs_loop = any(d in LOOP_DIMENSIONS for d in args.dimensions)
        if client_factory is None and needs_loop:
            owned_client = OllamaModelClient(args.ollama_host)

            def client_factory(_tier, _think, _task):  # type: ignore[no-untyped-def]
                return owned_client

        if loop_router is None and needs_loop:
            # Every tier resolves to the one model under test (a pinned single-model
            # eval), so the agent loop always runs the requested tag.
            loop_router = ModelRouter({"fast": args.model, "quality": args.model})
            loop_router.set_active(args.model)

        the_judge = judge
        owned_judge_client: OllamaModelClient | None = None
        if the_judge is None and args.judge_model:
            # The judge may live on a different engine than the model under test (a
            # Gemma judge needs an engine where think:false works; a newer model under
            # test needs a newer engine). Fall back to the model's host when unset.
            judge_host = args.judge_ollama_host or args.ollama_host
            owned_judge_client = OllamaModelClient(judge_host)
            the_judge = ModelJudge(owned_judge_client, args.judge_model)
        try:
            return await run_suite(
                model=args.model,
                tiers=args.tiers,
                think_modes=args.think_modes,
                samples=args.samples,
                dimensions=args.dimensions,
                suite_version=args.taskset,
                surface_for=factory,
                notes_for=notes_for,
                keep_draws=args.keep_draws,
                client_for=client_factory,
                router=loop_router,
                host_label=args.host_label,
                temperature=args.temperature,
                seed=args.seed,
                judge=the_judge,
            )
        finally:
            if owned_client is not None:
                await owned_client.aclose()
            if owned_judge_client is not None:
                await owned_judge_client.aclose()

    report = asyncio.run(_execute())
    report.generated_at = datetime.now(UTC).isoformat()

    if args.json:
        print(json.dumps(dataclasses.asdict(report), indent=2))
    else:
        print(render_scorecard(report))

    if args.emit_baseline:
        path = _write_baseline(report, args.baseline_dir)
        if not args.json:
            print(f"\nBaseline written to {path}")

    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entry point referenced by the ``sotto-eval`` script.

    Arguments:
        argv: Optional argument vector; defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code.
    """
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    run(args)
    return 0
