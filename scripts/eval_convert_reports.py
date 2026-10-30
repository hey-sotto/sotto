#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Convert committed eval reports to the one-model shape and restamp their verdicts (#418).

Two idempotent steps run on every report file it is pointed at.

Convert. A report in the pre-#418 shape has a top-level ``tiers_run`` key. The
converter keeps only the tasks run under ``tiers_run[0]`` (a run over two tiers
measured the same model twice), deletes ``tier`` from every task, and deletes
``role_under_test``, ``tiers_run`` and ``verdicts``. Every other key, including
``prompt_notes_used`` and ``prompt_notes_sha256``, is kept as it is.

Restamp. Every report, converted or already in the new shape, gets ``verdict``
set to its model's row verdict in ``comparison.json``, or null when the model has
no row. A report in an ``untuned`` directory always gets null: its row's verdict
describes the tuned run. A file is rewritten only when it was converted or its
verdict changed, so a second run prints ``0 converted, 0 restamped``.

A fresh run's verdict (``sotto-eval`` judges it against the comparison it ran
beside) is not its row's verdict, and a rebuilt ``comparison.json`` can move a
model's verdict, so refresh the committed reports in this order, from
``server/orchestrator``::

    # 1. Convert any old-shape report and restamp from the current comparison.json.
    uv run python ../../scripts/eval_convert_reports.py eval/baselines/v1 \
        eval/comparison/v1/untuned
    # 2. Rebuild comparison.json from the reports.
    uv run python -m orchestrator.eval.comparison_build
    # 3. Restamp again, so every report carries the rebuilt row's verdict.
    uv run python ../../scripts/eval_convert_reports.py eval/baselines/v1 \
        eval/comparison/v1/untuned
    # 4. Regenerate the evaluations pages.
    uv run python -m orchestrator.eval.pagegen --out-dir ../../docs

Files that are not reports (``comparison.json`` itself) are skipped, and so is a
missing directory. ``--comparison`` defaults to the committed v1 artifact, found
relative to this script. Standard library only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_COMPARISON = (
    Path(__file__).resolve().parents[1]
    / "server"
    / "orchestrator"
    / "eval"
    / "comparison"
    / "v1"
    / "comparison.json"
)
_REMOVED_KEYS = ("role_under_test", "tiers_run", "verdicts")


def _row_verdicts(comparison: Path) -> dict[str, dict]:
    """Read each model's verdict object out of ``comparison.json``.

    Arguments:
        comparison: The comparison artifact.

    Returns:
        The ``verdict`` object of each row, keyed by model tag.
    """
    rows = json.loads(comparison.read_text())["rows"]
    return {row["model_tag"]: row["verdict"] for row in rows}


def _report_files(targets: list[Path]) -> list[Path]:
    """Expand the command-line targets into the JSON files to look at.

    Arguments:
        targets: Report files or directories of them.

    Returns:
        Every ``*.json`` file named or found directly inside a named directory,
        in the order given (sorted within a directory). A missing target is
        reported and skipped.
    """
    files: list[Path] = []
    for target in targets:
        if target.is_dir():
            files.extend(sorted(target.glob("*.json")))
        elif target.is_file():
            files.append(target)
        else:
            print(f"skipped {target}: does not exist")
    return files


def convert(data: dict, *, name: str) -> int:
    """Rewrite one old-shape report in place, leaving its verdict to the restamp.

    Arguments:
        data: The parsed report, which has a ``tiers_run`` key.
        name: The report's file name, for the error message.

    Returns:
        How many tasks were dropped because they ran under a second tier.

    Raises:
        SystemExit: When ``tiers_run`` is empty, so the tier to keep is unknown.
    """
    if not data["tiers_run"]:
        raise SystemExit(f"{name}: tiers_run is empty, so there is no tier to keep")
    tier = data["tiers_run"][0]
    dropped = 0
    for dimension in data["dimensions"]:
        kept = [task for task in dimension["tasks"] if task["tier"] == tier]
        dropped += len(dimension["tasks"]) - len(kept)
        for task in kept:
            del task["tier"]
        dimension["tasks"] = kept
    for key in _REMOVED_KEYS:
        data.pop(key, None)
    return dropped


def _is_report(data: object) -> bool:
    """Whether a parsed JSON file is an eval report (``comparison.json`` is not)."""
    return isinstance(data, dict) and "model_tag" in data and "dimensions" in data


def main(argv: list[str] | None = None) -> int:
    """Convert and restamp every report among the given files and directories.

    Arguments:
        argv: Command-line arguments, defaulting to ``sys.argv``.

    Returns:
        The exit code, 0 on success.
    """
    parser = argparse.ArgumentParser(prog="eval_convert_reports", description=__doc__)
    parser.add_argument("--comparison", type=Path, default=DEFAULT_COMPARISON)
    parser.add_argument("targets", nargs="+", type=Path, help="Report files or directories.")
    args = parser.parse_args(argv)

    verdicts = _row_verdicts(args.comparison)
    converted = restamped = 0
    for path in _report_files(args.targets):
        data = json.loads(path.read_text())
        if not _is_report(data):
            continue
        was_old = "tiers_run" in data
        if was_old:
            dropped = convert(data, name=str(path))
            converted += 1
            print(f"converted {path} (dropped {dropped} duplicate-tier tasks)")
        untuned = path.parent.name == "untuned"
        verdict = None if untuned else verdicts.get(data["model_tag"])
        stale = "verdict" not in data or data["verdict"] != verdict
        data["verdict"] = verdict
        if stale and not was_old:
            restamped += 1
            print(f"restamped {path}")
        if was_old or stale:
            path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(f"{converted} converted, {restamped} restamped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
