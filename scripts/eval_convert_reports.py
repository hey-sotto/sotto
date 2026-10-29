#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Convert committed eval reports to the one-model shape (#418).

Kept for provenance: it is how the reports committed before #418 reached the
shape ``orchestrator.eval.baseline.from_json`` reads. Run from the repo root:

    uv run --project server/orchestrator python scripts/eval_convert_reports.py \\
        server/orchestrator/eval/baselines/v1 server/orchestrator/eval/comparison/v1/untuned

A report in the old shape has a top-level ``tiers_run`` key. For each one the
converter keeps only the tasks run under ``tiers_run[0]`` (a run over two tiers
measured the same model twice), deletes ``tier`` from every task, deletes
``role_under_test``, ``tiers_run`` and ``verdicts``, and sets ``verdict`` to the
model's row verdict in ``comparison.json``, or null when the model has no row.
A report in an ``untuned`` directory always gets null: its row's verdict
describes the tuned run. Every other key, including ``prompt_notes_used`` and
``prompt_notes_sha256``, is kept as it is.

Anything without ``tiers_run`` (``comparison.json``, an already-converted
report) is left untouched, so a second run reports ``0 converted``. A missing
directory is skipped. Standard library only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_COMPARISON = Path("server/orchestrator/eval/comparison/v1/comparison.json")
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


def convert(data: dict, *, verdict: dict | None) -> int:
    """Rewrite one old-shape report in place.

    Arguments:
        data: The parsed report, which has a ``tiers_run`` key.
        verdict: The verdict object to record, or None.

    Returns:
        How many tasks were dropped because they ran under a second tier.
    """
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
    data["verdict"] = verdict
    return dropped


def main(argv: list[str] | None = None) -> int:
    """Convert every old-shape report among the given files and directories.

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
    converted = 0
    for path in _report_files(args.targets):
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or "tiers_run" not in data:
            continue
        untuned = path.parent.name == "untuned"
        verdict = None if untuned else verdicts.get(data["model_tag"])
        dropped = convert(data, verdict=verdict)
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        converted += 1
        print(f"converted {path} (dropped {dropped} duplicate-tier tasks)")
    print(f"{converted} converted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
