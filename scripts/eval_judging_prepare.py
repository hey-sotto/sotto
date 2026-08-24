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
import json
import pathlib
import random
import re

MODEL_RE = re.compile(r"^#{10} (.+?) #{10}$")
FIX_RE = re.compile(r"^===== \[(.+?)/(.+?)\] =====$")
REPLY_RE = re.compile(r"^--- reply\[(\d+)\] \(\d+ chars\) ---$")
STOP_RE = re.compile(r"^(#{10} |===== \[|--- reply\[|\[)")

SHUFFLE_SEED = 1729  # fixed, so the blind ordering is reproducible


def parse_file(path: str) -> list[dict]:
    items: list[dict] = []
    model = dim = task = user = rubric = None
    lines = pathlib.Path(path).read_text().splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if m := MODEL_RE.match(line):
            model = m.group(1)
        elif m := FIX_RE.match(line):
            dim, task = m.group(1), m.group(2)
        elif line.startswith("USER: "):
            user = line[len("USER: ") :]
        elif line.startswith("RUBRIC: "):
            rubric = line[len("RUBRIC: ") :]
        elif m := REPLY_RE.match(line):
            sample = int(m.group(1))
            body: list[str] = []
            i += 1
            while i < len(lines) and not STOP_RE.match(lines[i]):
                body.append(lines[i])
                i += 1
            items.append(
                {
                    "model": model,
                    "dim": dim,
                    "task_id": task,
                    "user": user,
                    "rubric": rubric,
                    "sample": sample,
                    "reply": "\n".join(body).strip(),
                }
            )
            continue
        i += 1
    return items


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("captures", nargs="+")
    args = ap.parse_args()

    all_items: list[dict] = []
    for p in args.captures:
        all_items.extend(parse_file(p))
    order = list(range(len(all_items)))
    random.Random(SHUFFLE_SEED).shuffle(order)

    blind, key = [], {}
    for opaque, idx in enumerate(order):
        it = all_items[idx]
        iid = f"item_{opaque:03d}"
        blind.append({"id": iid, "user": it["user"], "rubric": it["rubric"], "reply": it["reply"]})
        key[iid] = {
            "model": it["model"],
            "dim": it["dim"],
            "task_id": it["task_id"],
            "sample": it["sample"],
        }

    out = pathlib.Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "blind_items.json").write_text(json.dumps(blind, indent=1))
    (out / "key.json").write_text(json.dumps(key, indent=1))
    models = sorted({v["model"] for v in key.values()})
    print(
        f"parsed {len(all_items)} items across {len(models)} models"
    )


if __name__ == "__main__":
    main()
