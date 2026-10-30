#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Drive the per-model prompt-notes tuning loop and keep an auditable run directory (#419).

Run from the orchestrator package env (``server/orchestrator``):

    uv run python ../../scripts/prompt_notes_tune.py init  --model TAG
    uv run python ../../scripts/prompt_notes_tune.py run   --model TAG --round N
    uv run python ../../scripts/prompt_notes_tune.py score --model TAG --round N

Round 0 runs with no notes. After each round the grader subagent grades the blind
set and the reviewer subagent writes the next round's notes; neither is a script, see
``scripts/README-prompt-notes.md``. A run lives under
``server/orchestrator/eval/tuning/v1/runs/<stem>/``, where ``<stem>`` is the model's
notes file name without ``.txt``.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from orchestrator.agent import PromptAssembler
from orchestrator.config import DEFAULT_OLLAMA_HOST
from orchestrator.eval import cli
from orchestrator.eval.baseline import from_json, to_json
from orchestrator.eval.capture import build_blind_set, capture_replies, load_verdicts, parse_capture
from orchestrator.eval.cli import notes_lookup_from_args
from orchestrator.eval.dimensions import DIMENSIONS
from orchestrator.eval.fixture_counts import judged_fixture_counts, report_fixture_counts
from orchestrator.eval.judge import judged_tasks
from orchestrator.eval.separation import load_scored_entities
from orchestrator.eval.surfaces import NativeChatSurface
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.tuning import (
    TUNING_SAMPLES,
    TUNING_SEED,
    TUNING_TASKSET,
    TUNING_TEMPERATURE,
    RoundRecord,
    best_round,
    make_round_record,
    next_action,
    render_core_prompt,
    render_failures,
)
from orchestrator.eval.types import EvalReport, EvalTask
from orchestrator.model.tags import canonical_tag
from orchestrator.prompt_notes import notes_file_name, notes_sha256, validate_notes

DEFAULT_RUNS_ROOT = (
    Path(__file__).resolve().parents[1]
    / "server"
    / "orchestrator"
    / "eval"
    / "tuning"
    / "v1"
    / "runs"
)
HOST_LABEL = "mini"
# The engine every run is pinned to: a newer Ollama breaks think:false for Gemma
# (ollama/ollama#17823). `init --allow-engine X` is the explicit escape hatch.
PINNED_ENGINE = "0.32.5"
_HTTP_TIMEOUT_S = 10


def get_json(host: str, path: str) -> dict:
    """Read one JSON endpoint of the Ollama host.

    Arguments:
        host: The Ollama base URL.
        path: The endpoint path, for example ``/api/ps``.

    Returns:
        The decoded JSON body.

    Raises:
        SystemExit: When the host is unreachable or answers with something unreadable.
    """
    url = f"{host.rstrip('/')}{path}"
    try:
        with urllib.request.urlopen(url, timeout=_HTTP_TIMEOUT_S) as response:
            return json.load(response)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {url}: {exc}") from exc


def fetch_model_facts(host: str, tag: str) -> dict[str, str]:
    """Read the model build and engine version a tuning run is pinned to.

    Arguments:
        host: The Ollama base URL.
        tag: The model tag.

    Returns:
        ``{"digest", "engine"}``: the model's digest from ``/api/tags`` and the
        engine version from ``/api/version``.

    Raises:
        SystemExit: When the host is unreachable or does not list the model.
    """
    wanted = canonical_tag(tag)
    for entry in get_json(host, "/api/tags").get("models", []):
        name = entry.get("name") or entry.get("model") or ""
        if canonical_tag(name) == wanted:
            engine = get_json(host, "/api/version")["version"]
            return {"digest": str(entry["digest"]), "engine": str(engine)}
    raise SystemExit(f"{host.rstrip('/')} does not list model {tag!r}; pull it first")


def _stem(tag: str) -> str:
    return notes_file_name(tag).removesuffix(".txt")


def _run_dir(args: argparse.Namespace) -> Path:
    return Path(args.runs_root) / _stem(args.model)


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"cannot read {path}: {exc}") from exc


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _load_model_json(run: Path) -> dict[str, str]:
    path = run / "model.json"
    if not path.is_file():
        raise SystemExit(f"{path} is missing; run `init` for this model first")
    return _read_json(path)  # type: ignore[return-value]


def _cmd_init(args: argparse.Namespace) -> int:
    run = _run_dir(args)
    if (run / "model.json").exists():
        raise SystemExit(f"{run / 'model.json'} already exists; a run is initialised once")
    facts = fetch_model_facts(args.host, args.model)
    if facts["engine"] not in {PINNED_ENGINE, args.allow_engine}:
        raise SystemExit(
            f"the host runs Ollama {facts['engine']}, not the pinned {PINNED_ENGINE}; "
            f"pass --allow-engine {facts['engine']} to pin a run to it anyway"
        )
    (run / "round-0").mkdir(parents=True, exist_ok=True)
    (run / "round-0" / "notes.txt").write_text("", encoding="utf-8")
    (run / "core_prompt.md").write_text(render_core_prompt(), encoding="utf-8")
    _write_json(
        run / "model.json",
        {
            "tag": args.model,
            "canonical_tag": canonical_tag(args.model),
            "digest": facts["digest"],
            "engine": facts["engine"],
            "host": args.host,
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    print(f"initialised {run}")
    return 0


def _check_notes(text: str) -> None:
    """Fail with every problem in the notes, without naming a scored-suite entity.

    The reviewer who wrote the notes reads this output, and must stay blind to the
    scored suite, so entity hits are reported as a count only.
    """
    problems = validate_notes(text, forbidden_entities=load_scored_entities())
    if not problems:
        return
    generic = validate_notes(text)
    entity_hits = len(problems) - len(generic)
    lines = list(generic)
    if entity_hits:
        lines.append(f"notes name {entity_hits} scored-suite entities (names withheld)")
    listed = "\n".join(f"  - {line}" for line in lines)
    raise SystemExit(f"the notes are not valid:\n{listed}")


def _check_pinned(model: dict[str, str], facts: dict[str, str]) -> None:
    for key in ("digest", "engine"):
        if facts[key] != model[key]:
            raise SystemExit(
                f"{key} changed since init: model.json has {model[key]!r}, "
                f"the host reports {facts[key]!r}. A run is one build on one engine."
            )


def eval_args(model: str, host: str, *, samples: int, extra: list[str]) -> argparse.Namespace:
    """Parse the sotto-eval flags every tuning round and acceptance leg shares.

    Arguments:
        model: The model tag under test.
        host: The Ollama base URL.
        samples: Draws per cell.
        extra: Further flags, such as the taskset, ``--keep-draws`` and the notes choice.

    Returns:
        The parsed eval arguments: fast tier, thinking off, the tuning temperature and
        seed, and the mini's host label.
    """
    flags = [
        ("--model", model),
        ("--tiers", "fast"),
        ("--think", "off"),
        ("--samples", str(samples)),
        ("--temperature", str(TUNING_TEMPERATURE)),
        ("--seed", str(TUNING_SEED)),
        ("--host-label", HOST_LABEL),
        ("--ollama-host", host),
    ]
    argv = [part for pair in flags for part in pair]
    return cli.build_parser().parse_args([*argv, *extra])


def _eval_args(args: argparse.Namespace, notes_flag: list[str]) -> argparse.Namespace:
    return eval_args(
        args.model,
        args.host,
        samples=TUNING_SAMPLES,
        extra=["--taskset", TUNING_TASKSET, "--keep-draws", *notes_flag],
    )


def _refuse_after_stop(earlier: list[RoundRecord], round_number: int) -> None:
    """Refuse a round the loop has already ended before.

    ``next_action`` says stop after the last allowed revision, after an ineligible
    round, and after a round that did not beat the best one before it. A round past
    that point must not run or be scored, or it could become the best round and reach
    acceptance outside the published stop rule.

    Arguments:
        earlier: The scored rounds before this one, round 0 first.
        round_number: The round being run or scored.

    Raises:
        SystemExit: When the last earlier round ended the loop.
    """
    if earlier and next_action(earlier) == "stop":
        raise SystemExit(
            f"round {earlier[-1].round} ended the loop (NEXT: stop), so round "
            f"{round_number} is not run or scored"
        )


async def capture_to_file(
    host: str,
    model: str,
    label: str,
    eval_args: argparse.Namespace,
    tasks: list[tuple[str, EvalTask]],
    samples: int,
    out_path: Path,
) -> None:
    """Capture a model's replies to the judged fixtures into one file.

    The prompt notes (or their absence) come from ``eval_args``, so the captured
    requests match the ones the report was scored on.

    Arguments:
        host: The Ollama base URL.
        model: The backend model tag to request.
        label: The run label written into the capture header.
        eval_args: The parsed eval flags that carry the notes choice.
        tasks: ``(dimension, task)`` pairs to capture.
        samples: Draws per task.
        out_path: Where the capture is written.
    """
    assembler = PromptAssembler(notes_for=notes_lookup_from_args(eval_args))
    surface = NativeChatSurface(host)
    try:
        with out_path.open("w", encoding="utf-8") as out:
            await capture_replies(
                out,
                surface=surface,
                model=model,
                label=label,
                tasks=tasks,
                samples=samples,
                assembler=assembler,
                temperature=TUNING_TEMPERATURE,
                seed=TUNING_SEED,
            )
    finally:
        await surface.aclose()


def _cmd_run(args: argparse.Namespace) -> int:
    run = _run_dir(args)
    round_dir = run / f"round-{args.round}"
    model = _load_model_json(run)
    _refuse_after_stop([r for r in _load_rounds(run) if r.round < args.round], args.round)
    notes_path = round_dir / "notes.txt"
    if args.round == 0:
        notes_flag = ["--no-prompt-notes"]
    else:
        if not notes_path.is_file():
            raise SystemExit(f"{notes_path} is missing; the reviewer writes it before the round")
        _check_notes(notes_path.read_text(encoding="utf-8"))
        notes_flag = ["--prompt-notes-file", str(notes_path)]
    if (round_dir / "report.json").exists():
        # Name the outputs, not the directory: the round directory also holds the
        # reviewer's notes.txt, which a redo must keep.
        raise SystemExit(
            f"round {args.round} already has a report; to redo it, remove report.json, "
            f"capture.out and grade/ from {round_dir} (keep notes.txt)"
        )
    _check_pinned(model, fetch_model_facts(args.host, args.model))

    parsed = _eval_args(args, notes_flag)
    report = cli.run(parsed)
    round_dir.mkdir(parents=True, exist_ok=True)
    (round_dir / "report.json").write_text(to_json(report), encoding="utf-8")  # type: ignore[arg-type]

    capture_path = round_dir / "capture.out"
    asyncio.run(
        capture_to_file(
            args.host,
            args.model,
            args.model,
            parsed,
            judged_tasks(TUNING_TASKSET),
            TUNING_SAMPLES,
            capture_path,
        )
    )
    blind, key = build_blind_set(parse_capture(capture_path.read_text(encoding="utf-8")))
    _write_json(round_dir / "grade" / "blind_items.json", blind)
    _write_json(round_dir / "grade" / "key.json", key)
    print(f"round {args.round}: report, capture and blind set written under {round_dir}")
    return 0


def _load_rounds(run: Path) -> list[RoundRecord]:
    path = run / "rounds.json"
    if not path.is_file():
        return []
    return [RoundRecord(**row) for row in _read_json(path)]  # type: ignore[union-attr]


def _check_report_notes(report: EvalReport, round_number: int, notes_text: str | None) -> None:
    """Refuse a round whose report was not run with the notes the round records.

    Arguments:
        report: The round's report.
        round_number: The round being scored.
        notes_text: The round's ``notes.txt``, or None for round 0.

    Raises:
        SystemExit: When round 0's report used notes, or a later round's report used
            no notes or notes with a different fingerprint.
    """
    if notes_text is None:
        if report.prompt_notes_used is not False:
            raise SystemExit(
                "round 0 is the no-notes round, but its report.json was run with notes "
                f"(sha {report.prompt_notes_sha256!r}); re-run round 0"
            )
        return
    want = notes_sha256(notes_text)
    if report.prompt_notes_sha256 != want:
        raise SystemExit(
            f"round {round_number}: report.json was run with notes sha "
            f"{report.prompt_notes_sha256!r}, but notes.txt hashes to {want!r}; the scored "
            "notes must be the notes that ran"
        )


def _cmd_score(args: argparse.Namespace) -> int:
    run = _run_dir(args)
    round_dir = run / f"round-{args.round}"
    _load_model_json(run)
    report = from_json((round_dir / "report.json").read_text(encoding="utf-8"))
    notes_text = None if args.round == 0 else (round_dir / "notes.txt").read_text(encoding="utf-8")
    _check_report_notes(report, args.round, notes_text)
    capture = parse_capture((round_dir / "capture.out").read_text(encoding="utf-8"))
    key = _read_json(round_dir / "grade" / "key.json")
    verdicts = load_verdicts(round_dir / "grade" / "verdicts_strict.jsonl")

    earlier = [r for r in _load_rounds(run) if r.round < args.round]
    if [r.round for r in earlier] != list(range(args.round)):
        raise SystemExit(f"score rounds in order: rounds 0..{args.round - 1} are not all scored")
    _refuse_after_stop(earlier, args.round)
    baseline = earlier[0] if earlier else None

    counts = report_fixture_counts(report) + judged_fixture_counts(key, verdicts, args.model)  # type: ignore[arg-type]
    record = make_round_record(args.round, notes_text, counts, baseline)

    by_slot = {(i.label, i.dim, i.task_id, i.sample): i for i in capture}
    judged = []
    for item_id, meta in sorted(key.items()):  # type: ignore[union-attr]
        item = by_slot.get((meta["model"], meta["dim"], meta["task_id"], meta["sample"]))
        if item is None:
            raise SystemExit(f"{item_id} is in key.json but not in capture.out")
        judged.append((item, verdicts[item_id]))
    tasks = {
        (t.dimension, t.task_id): t for d in DIMENSIONS for t in load_taskset(TUNING_TASKSET, d)
    }

    rounds = [*earlier, record]
    best = best_round(rounds)
    _write_json(round_dir / "score.json", dataclasses.asdict(record))
    (round_dir / "failures.md").write_text(render_failures(report, judged, tasks), encoding="utf-8")
    _write_json(run / "rounds.json", [dataclasses.asdict(r) for r in rounds])
    _write_json(
        run / "best.json",
        {"round": best.round, "notes_sha256": best.notes_sha256, "score": best.score},
    )
    print(f"round {record.round}: score {record.score:.3f}, eligible {record.eligible}")
    print(f"best so far: round {best.round} ({best.score:.3f})")
    print(f"NEXT: {next_action(rounds)}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--model", required=True, help="Model tag being tuned.")
    common.add_argument(
        "--runs-root",
        default=str(DEFAULT_RUNS_ROOT),
        help="Directory the per-model run directories live under.",
    )
    hosted = argparse.ArgumentParser(add_help=False)
    hosted.add_argument(
        "--host",
        default=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
        help="Ollama base URL (default: $OLLAMA_HOST).",
    )
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", parents=[common, hosted], help="Create the run directory.")
    init.add_argument(
        "--allow-engine",
        default=None,
        metavar="VERSION",
        help=f"Pin the run to this Ollama version instead of {PINNED_ENGINE}.",
    )
    run = sub.add_parser("run", parents=[common, hosted], help="Run and capture one round.")
    run.add_argument("--round", type=int, required=True)
    score = sub.add_parser("score", parents=[common], help="Score one graded round.")
    score.add_argument("--round", type=int, required=True)
    return parser


def main(argv: list[str]) -> int:
    """Run one tuning subcommand.

    Arguments:
        argv: The argument vector without the program name.

    Returns:
        The process exit code.
    """
    args = _build_parser().parse_args(argv)
    if args.command != "init" and args.round < 0:
        raise SystemExit("--round must be at least 0")
    handlers = {"init": _cmd_init, "run": _cmd_run, "score": _cmd_score}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
