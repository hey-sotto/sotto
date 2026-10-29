#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Parse capture files (from eval_judging_capture.py) into a BLIND, shuffled
grading set the graders see, plus a private de-anon key. Opaque item ids and a
deterministic shuffle (fixed seed) keep the set reproducible and free of any model
identity, so no grader can infer which model produced a reply.

    python scripts/eval_judging_prepare.py --out-dir grade captures/*.out

Writes <out-dir>/blind_items.json (graders' input) and <out-dir>/key.json (private).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib

from orchestrator.eval.capture import build_blind_set, parse_capture


def parse_file(path: str) -> list[dict]:
    """Parse one capture file into dicts keyed ``model``, ``dim``, ``task_id``,
    ``user``, ``rubric``, ``sample``, ``reply`` (``model`` is the header label).
    """
    items = []
    for item in parse_capture(pathlib.Path(path).read_text()):
        row = dataclasses.asdict(item)
        row["model"] = row.pop("label")
        items.append(row)
    return items


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("captures", nargs="+")
    args = ap.parse_args()

    items = [item for p in args.captures for item in parse_capture(pathlib.Path(p).read_text())]
    blind, key = build_blind_set(items)

    out = pathlib.Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "blind_items.json").write_text(json.dumps(blind, indent=1))
    (out / "key.json").write_text(json.dumps(key, indent=1))
    models = sorted({v["model"] for v in key.values()})
    print(f"parsed {len(items)} items across {len(models)} models")


if __name__ == "__main__":
    main()
