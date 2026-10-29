#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Dump the judged-task replies for one or more models to a capture file, so any
judge grades the SAVED replies with no model re-run (generate-once-judge-many).

Faithful prompts via the real PromptAssembler (eval.fidelity.build_request),
thinking off (the production posture). Run from the orchestrator package env:

    uv run python scripts/eval_judging_capture.py \
        --host http://localhost:11434 --samples 2 \
        --out captures/gemma.out gemma4:26b-mlx gemma4:31b-mlx

A model's shipped prompt notes ride in the prompt by default. For a paired
untuned/tuned capture of one model, give each run its own header with --label and
pick the notes with --no-prompt-notes or --prompt-notes-file:

    ... --label gemma4:26b-mlx#untuned --no-prompt-notes gemma4:26b-mlx
    ... --label gemma4:26b-mlx#tuned --prompt-notes-file notes.md gemma4:26b-mlx

The output format is line-oriented and parsed by eval_judging_prepare.py.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from orchestrator.agent import PromptAssembler
from orchestrator.eval import SUITE_VERSION
from orchestrator.eval.capture import capture_replies
from orchestrator.eval.cli import notes_lookup_from_args
from orchestrator.eval.judge import judged_tasks
from orchestrator.eval.surfaces import NativeChatSurface


async def _run(args: argparse.Namespace, out) -> None:
    # Every judged single-turn fixture across the registry (judged_tasks skips the
    # loop dimensions, whose fixtures a single build_request prompt cannot replay).
    tasks = judged_tasks(args.taskset)
    assembler = PromptAssembler(notes_for=notes_lookup_from_args(args))
    surface = NativeChatSurface(args.host)
    try:
        for model in args.models:
            await capture_replies(
                out,
                surface=surface,
                model=model,
                label=args.label or model,
                tasks=tasks,
                samples=args.samples,
                assembler=assembler,
            )
    finally:
        await surface.aclose()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True, help="Ollama-compatible base URL.")
    ap.add_argument("--samples", type=int, default=2)
    ap.add_argument("--out", default="-", help="Output file, or - for stdout.")
    ap.add_argument(
        "--label",
        default=None,
        help="Header label for the run (default: the model tag). Needs exactly one model.",
    )
    ap.add_argument(
        "--taskset",
        default=SUITE_VERSION,
        help=f"Taskset version to take fixtures from (default: {SUITE_VERSION}).",
    )
    notes = ap.add_mutually_exclusive_group()
    notes.add_argument(
        "--no-prompt-notes",
        action="store_true",
        help="Capture without per-model prompt notes (the untuned side of a pair).",
    )
    notes.add_argument(
        "--prompt-notes-file",
        default=None,
        metavar="PATH",
        help="Capture with the notes in this file in place of the shipped notes.",
    )
    ap.add_argument("models", nargs="+")
    args = ap.parse_args()
    if args.label and len(args.models) != 1:
        ap.error("--label names one run, so it needs exactly one model")
    out = sys.stdout if args.out == "-" else open(args.out, "w")  # noqa: SIM115
    try:
        asyncio.run(_run(args, out))
    finally:
        if out is not sys.stdout:
            out.close()


if __name__ == "__main__":
    main()
