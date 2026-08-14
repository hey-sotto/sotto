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
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from ..config import DEFAULT_OLLAMA_HOST
from . import SUITE_VERSION
from .dimensions import DIMENSIONS
from .report import render_scorecard
from .runner import run_suite
from .surfaces import NativeChatSurface
from .types import EvalReport

# The full model-scored dimension matrix the CLI runs when none are named, derived
# from the DIMENSIONS registry so a dimension added there is picked up here with no
# separate edit. Sorted for stable, reproducible output. The memory host-behavior
# dimension is deliberately excluded: it has no per-turn model scorer and is not run
# through the surface loop (see run_suite); it lives in HOST_CHECKS instead.
DEFAULT_DIMENSIONS = tuple(sorted(DIMENSIONS))


def sanitize_tag(tag: str) -> str:
    """Turn a model tag into a filesystem-safe baseline file stem.

    Arguments:
        tag: The model tag, for example ``gemma4:26b-mlx``.

    Returns:
        The tag with ``:``, ``/``, and spaces replaced by underscores, hyphens
        kept, so ``gemma4:26b-mlx`` becomes ``gemma4_26b-mlx``.
    """
    return re.sub(r"[:/ ]", "_", tag)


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
    parser.add_argument("--model", required=True, help="Backend model tag to evaluate.")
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
        "--temperature", type=float, default=0.0, help="Sampling temperature (default: 0.0)."
    )
    parser.add_argument("--seed", type=int, default=7, help="Base sampling seed (default: 7).")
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
    return parser


def _write_baseline(report: EvalReport, baseline_dir: str) -> Path:
    """Write a report as a baseline artifact and return its path.

    The codec is deliberately the plain ``dataclasses.asdict`` dump for now; Phase
    E replaces it with the versioned baseline codec (``baseline.to_json``).

    Arguments:
        report: The stamped report to serialize.
        baseline_dir: The root directory baselines are written under.

    Returns:
        The path the baseline was written to.
    """
    out_dir = Path(baseline_dir) / report.suite_version
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{sanitize_tag(report.model_tag)}.json"
    path.write_text(json.dumps(dataclasses.asdict(report), indent=2))
    return path


def run(args: argparse.Namespace, *, surface_for=None) -> EvalReport:  # type: ignore[no-untyped-def]
    """Run the suite for parsed arguments, print output, and return the report.

    Builds a :class:`NativeChatSurface` per (tier, think) pair from
    ``--ollama-host`` unless a ``surface_for`` factory is injected (tests inject a
    scripted one so no live model is needed). Stamps ``generated_at`` at this
    boundary, then prints the scorecard or JSON and optionally writes a baseline.

    Arguments:
        args: The parsed CLI arguments.
        surface_for: Optional surface factory ``(tier, think) -> ModelSurface``
            overriding the default native surface (for tests).

    Returns:
        The stamped EvalReport.
    """
    factory = surface_for
    if factory is None:

        def factory(_tier: str, _think: str) -> NativeChatSurface:
            return NativeChatSurface(args.ollama_host)

    report = asyncio.run(
        run_suite(
            model=args.model,
            tiers=args.tiers,
            think_modes=args.think_modes,
            samples=args.samples,
            dimensions=args.dimensions,
            suite_version=SUITE_VERSION,
            surface_for=factory,
            host_label=args.host_label,
            temperature=args.temperature,
            seed=args.seed,
        )
    )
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
