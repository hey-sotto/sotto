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

The output format is line-oriented and parsed by eval_judging_prepare.py.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from orchestrator.eval.fidelity import build_request
from orchestrator.eval.judge import judged_tasks
from orchestrator.eval.surfaces import NativeChatSurface


async def _run(host: str, models: list[str], samples: int, out) -> None:
    # Every judged single-turn fixture across the registry (judged_tasks skips the
    # loop dimensions, whose fixtures a single build_request prompt cannot replay).
    judged = judged_tasks("v1")
    surf = NativeChatSurface(host)
    for model in models:
        print(f"\n########## {model} ##########", file=out, flush=True)
        for dim, t in judged:
            print(f"\n===== [{dim}/{t.task_id}] =====", file=out, flush=True)
            print(f"USER: {t.user_message}", file=out, flush=True)
            print(f"RUBRIC: {t.params.get('judge_rubric', '')}", file=out, flush=True)
            for i in range(samples):
                req = build_request(t, model=model, temperature=0.7, seed=7 + i)
                o = await surf.generate(req, think="off")
                body = (o.content or "").strip()
                print(f"--- reply[{i}] ({len(body)} chars) ---", file=out, flush=True)
                print(body, file=out, flush=True)
    if surf._own:
        await surf._client.aclose()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True, help="Ollama-compatible base URL.")
    ap.add_argument("--samples", type=int, default=2)
    ap.add_argument("--out", default="-", help="Output file, or - for stdout.")
    ap.add_argument("models", nargs="+")
    args = ap.parse_args()
    out = sys.stdout if args.out == "-" else open(args.out, "w")  # noqa: SIM115
    try:
        asyncio.run(_run(args.host, args.models, args.samples, out))
    finally:
        if out is not sys.stdout:
            out.close()


if __name__ == "__main__":
    main()
