#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""One-shot paired acceptance run and decision record for tuned prompt notes (#419).

Run from the orchestrator package env (``server/orchestrator``):

    uv run python ../../scripts/prompt_notes_accept.py run    --model TAG
    uv run python ../../scripts/prompt_notes_accept.py decide --model TAG

``run`` tests the tuning loop's best notes once against the same model without notes:
same build, same engine, back to back, untuned first, 8 draws. ``decide`` applies the
published acceptance rules to the paired result once three blind graders have graded
it, writes the record, and ships the notes only when every rule passes. See
``scripts/README-prompt-notes.md``.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import prompt_notes_tune as tune

from orchestrator.config import DEFAULT_OLLAMA_HOST
from orchestrator.eval import cli
from orchestrator.eval.acceptance import ACCEPTANCE_SAMPLES, decide
from orchestrator.eval.baseline import SUITE_VERSION, from_json, to_json
from orchestrator.eval.capture import (
    build_blind_set,
    load_verdicts,
    parse_capture,
)
from orchestrator.eval.judge import judged_tasks
from orchestrator.eval.tuning import TUNING_SEED, TUNING_TEMPERATURE
from orchestrator.prompt_notes import notes_sha256

DEFAULT_NOTES_ROOT = (
    Path(__file__).resolve().parents[1]
    / "server"
    / "orchestrator"
    / "src"
    / "orchestrator"
    / "prompt_notes"
)
POLICIES = ("strict", "lenient", "holistic")
EXIT_REJECTED = 3


def _untuned_label(tag: str) -> str:
    return f"{tag}#untuned"


def _eval_args(args: argparse.Namespace, notes_flag: list[str]) -> argparse.Namespace:
    flags = [
        ("--model", args.model),
        ("--tiers", "fast"),
        ("--think", "off"),
        ("--samples", str(ACCEPTANCE_SAMPLES)),
        ("--temperature", str(TUNING_TEMPERATURE)),
        ("--seed", str(TUNING_SEED)),
        ("--host-label", tune.HOST_LABEL),
        ("--ollama-host", args.host),
    ]
    argv = [part for pair in flags for part in pair]
    return cli.build_parser().parse_args([*argv, *notes_flag])


def _best_round(run: Path) -> dict:
    path = run / "best.json"
    if not path.is_file():
        raise SystemExit(f"{path} is missing; score the tuning rounds first")
    return tune._read_json(path)  # type: ignore[return-value]


def _cmd_run(args: argparse.Namespace) -> int:
    run = tune._run_dir(args)
    acceptance = run / "acceptance"
    model = tune._load_model_json(run)
    if (acceptance / "decision.json").exists():
        raise SystemExit(
            f"{acceptance / 'decision.json'} exists; acceptance is one shot and is decided"
        )
    best = _best_round(run)
    if best["round"] == 0:
        raise SystemExit("no notes beat round 0; the model ships untuned")
    if acceptance.exists() and not args.restart:
        raise SystemExit(f"{acceptance} exists from an earlier run; pass --restart to redo it")

    best_notes = run / f"round-{best['round']}" / "notes.txt"
    notes_text = best_notes.read_text(encoding="utf-8")
    if notes_sha256(notes_text) != best["notes_sha256"]:
        raise SystemExit(
            f"{best_notes} no longer matches best.json; the tested notes must not move"
        )
    tune._check_notes(notes_text)
    tune._check_pinned(model, tune.fetch_model_facts(args.host, args.model))

    if acceptance.exists():
        shutil.rmtree(acceptance)
    acceptance.mkdir(parents=True)
    notes_path = acceptance / "notes.txt"
    notes_path.write_text(notes_text, encoding="utf-8")

    tasks = judged_tasks(SUITE_VERSION)
    legs = (
        ("untuned", _untuned_label(args.model), ["--no-prompt-notes"]),
        ("tuned", args.model, ["--prompt-notes-file", str(notes_path)]),
    )
    for name, label, notes_flag in legs:
        eval_args = _eval_args(args, notes_flag)
        report = cli.run(eval_args)
        (acceptance / f"{name}.json").write_text(to_json(report), encoding="utf-8")  # type: ignore[arg-type]
        asyncio.run(
            tune.capture_to_file(
                args.host,
                args.model,
                label,
                eval_args,
                tasks,
                ACCEPTANCE_SAMPLES,
                acceptance / f"capture_{name}.out",
            )
        )

    items = [
        *parse_capture((acceptance / "capture_untuned.out").read_text(encoding="utf-8")),
        *parse_capture((acceptance / "capture_tuned.out").read_text(encoding="utf-8")),
    ]
    blind, key = build_blind_set(items)
    tune._write_json(acceptance / "grade" / "blind_items.json", blind)
    tune._write_json(acceptance / "grade" / "key.json", key)
    print(f"acceptance run written under {acceptance}; next, grade it with three graders")
    return 0


def _load_policy_verdicts(grade: Path, policy: str, key: dict) -> dict[str, dict]:
    path = grade / f"verdicts_{policy}.jsonl"
    if not path.is_file():
        raise SystemExit(f"{path} is missing; the {policy} grader must run before `decide`")
    try:
        verdicts = load_verdicts(path)
    except ValueError as exc:
        raise SystemExit(f"the {policy} verdicts are not valid: {exc}") from exc
    missing = sorted(set(key) - set(verdicts))
    if missing:
        raise SystemExit(
            f"the {policy} verdicts miss {len(missing)} of {len(key)} blind ids "
            f"(first: {missing[0]}); regrade the whole set"
        )
    return verdicts


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cmd_decide(args: argparse.Namespace) -> int:
    run = tune._run_dir(args)
    acceptance = run / "acceptance"
    decision_path = acceptance / "decision.json"
    if decision_path.exists():
        raise SystemExit(f"{decision_path} exists; acceptance is one shot and is decided")
    grade = acceptance / "grade"
    for needed in (acceptance / "untuned.json", acceptance / "tuned.json", grade / "key.json"):
        if not needed.is_file():
            raise SystemExit(f"{needed} is missing; run `run` first")
    key = tune._read_json(grade / "key.json")
    verdicts = {p: _load_policy_verdicts(grade, p, key) for p in POLICIES}  # type: ignore[arg-type]

    notes_path = acceptance / "notes.txt"
    notes_text = notes_path.read_text(encoding="utf-8")
    try:
        decision = decide(
            untuned=from_json((acceptance / "untuned.json").read_text(encoding="utf-8")),
            tuned=from_json((acceptance / "tuned.json").read_text(encoding="utf-8")),
            key=key,  # type: ignore[arg-type]
            strict=verdicts["strict"],
            untuned_label=_untuned_label(args.model),
            tuned_label=args.model,
            notes_text=notes_text,
        )
    except ValueError as exc:
        raise SystemExit(f"the acceptance pair is not a sound comparison: {exc}") from exc

    tune._write_json(
        decision_path,
        {
            "model_tag": decision.model_tag,
            "accepted": decision.accepted,
            "notes_sha256": decision.notes_sha256,
            "untuned_sha256": _sha256_file(acceptance / "untuned.json"),
            "tuned_sha256": _sha256_file(acceptance / "tuned.json"),
            "rules": [dataclasses.asdict(r) for r in decision.rules],
            "untuned_counts": [dataclasses.asdict(c) for c in decision.untuned_counts],
            "tuned_counts": [dataclasses.asdict(c) for c in decision.tuned_counts],
            "decided_at": datetime.now(UTC).isoformat(),
        },
    )
    for rule in decision.rules:
        print(f"{'PASS' if rule.passed else 'FAIL'}  {rule.name}: {rule.detail}")
    if not decision.accepted:
        print(f"rejected: {args.model} ships without notes")
        return EXIT_REJECTED
    shipped = Path(args.notes_root) / f"{tune._stem(args.model)}.txt"
    shipped.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(notes_path, shipped)
    print(f"accepted: notes shipped to {shipped}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--model", required=True, help="Model tag being accepted.")
    common.add_argument(
        "--runs-root",
        default=str(tune.DEFAULT_RUNS_ROOT),
        help="Directory the per-model run directories live under.",
    )
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser(
        "run",
        parents=[common],
        help="Run the paired untuned and tuned acceptance legs.",
    )
    run.add_argument(
        "--host",
        default=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
        help="Ollama base URL (default: $OLLAMA_HOST).",
    )
    run.add_argument(
        "--restart",
        action="store_true",
        help="Discard a partial earlier acceptance run (never a decided one) and redo it.",
    )
    decide_parser = sub.add_parser(
        "decide",
        parents=[common],
        help="Apply the acceptance rules to the graded pair.",
    )
    decide_parser.add_argument(
        "--notes-root",
        default=str(DEFAULT_NOTES_ROOT),
        help="Where accepted notes are shipped (default: the orchestrator's prompt_notes dir).",
    )
    return parser


def main(argv: list[str]) -> int:
    """Run one acceptance subcommand.

    Arguments:
        argv: The argument vector without the program name.

    Returns:
        The process exit code: 0 for a run or an accepted decision, 3 for a rejected one.
    """
    args = _build_parser().parse_args(argv)
    handlers = {"run": _cmd_run, "decide": _cmd_decide}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
