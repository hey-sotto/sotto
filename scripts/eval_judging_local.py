# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Grade saved judged-task replies with a local ModelJudge, for the local-judge column.

Reads capture files from eval_judging_capture.py and grades every saved reply with the
shipped ModelJudge (temperature 0, fixed seed), so the local column grades the same
replies the frontier graders see and never re-runs the model under test. That split is
what lets a 48 GB mini produce it: the model under test and the judge never have to be
resident at the same time.

Writes one JSON per graded model in the baseline shape eval_judging_build.py's
``--local-json`` reads (``model_tag`` plus dimensions of judged tasks with a pass
``rate``). A model in the judge's own family is skipped, since a judge grading its own
family is the self-preference the method exists to avoid.

    uv run python ../../scripts/eval_judging_local.py \\
        --host http://localhost:11434 --judge-model gemma4:26b-mlx \\
        --out-dir /tmp/local /tmp/cap_qwen.out
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys

from orchestrator.eval.judge import ModelJudge, judged_tasks
from orchestrator.model.backends.ollama import OllamaModelClient

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from eval_judging_prepare import parse_file


def _family(tag: str) -> str:
    """The model family, the part of the tag before the first digit-bearing token."""
    return tag.split(":", 1)[0].rstrip("0123456789.")


async def _grade(host: str, judge_model: str, captures: list[str], out_dir: pathlib.Path) -> None:
    tasks = {f"{dim}/{t.task_id}": t for dim, t in judged_tasks("v1")}
    items = [it for path in captures for it in parse_file(path)]
    client = OllamaModelClient(host)
    judge = ModelJudge(client, judge_model)
    results: dict[str, dict[str, list[bool]]] = {}
    try:
        for it in items:
            if _family(it["model"]) == _family(judge_model):
                continue
            fixture = f"{it['dim']}/{it['task_id']}"
            verdict = await judge.grade(task=tasks[fixture], content=it["reply"])
            results.setdefault(it["model"], {}).setdefault(fixture, []).append(verdict.passed)
            print(
                f"{it['model']} {fixture}[{it['sample']}]: {'PASS' if verdict.passed else 'FAIL'}"
            )
    finally:
        await client.aclose()

    out_dir.mkdir(parents=True, exist_ok=True)
    for model, fixtures in results.items():
        by_dim: dict[str, list[dict]] = {}
        for fixture, passes in sorted(fixtures.items()):
            dim, task_id = fixture.split("/", 1)
            by_dim.setdefault(dim, []).append(
                {
                    "task_id": task_id,
                    "judged": True,
                    "stats": {
                        "n": len(passes),
                        "passes": sum(passes),
                        "rate": sum(passes) / len(passes),
                    },
                }
            )
        report = {
            "model_tag": model,
            "judge_model": judge_model,
            "dimensions": [{"dimension": d, "tasks": ts} for d, ts in sorted(by_dim.items())],
        }
        path = out_dir / f"{model.replace(':', '_')}.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        print(f"wrote {path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True, help="Ollama-compatible base URL serving the judge.")
    ap.add_argument("--judge-model", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("captures", nargs="+")
    args = ap.parse_args()
    asyncio.run(_grade(args.host, args.judge_model, args.captures, pathlib.Path(args.out_dir)))


if __name__ == "__main__":
    main()
