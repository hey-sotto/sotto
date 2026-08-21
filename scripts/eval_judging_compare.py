#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Compare verdicts across the three grading policies (strict / lenient / holistic),
all blind, same inputs. Cross-policy agreement is the reliability signal; agreement
of identical-prompt re-samples is not. Prints per-policy per-model pass rates and the
de-anonymized items where policies disagree.

    python scripts/eval_judging_compare.py --grade-dir grade
"""

from __future__ import annotations

import argparse
import json
import pathlib
from collections import defaultdict

POLICIES = {
    "strict": "verdicts_strict.jsonl",
    "lenient": "verdicts_lenient.jsonl",
    "holistic": "verdicts_holistic.jsonl",
}


def _load(p: pathlib.Path) -> dict[str, str]:
    out = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if line:
            o = json.loads(line)
            out[o["id"]] = o["verdict"]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade-dir", required=True)
    args = ap.parse_args()
    g = pathlib.Path(args.grade_dir)
    key = json.loads((g / "key.json").read_text())
    pol = {name: _load(g / f) for name, f in POLICIES.items()}
    ids = sorted(key)
    names = list(POLICIES)
    models = sorted({key[i]["model"] for i in ids})
    tasks = sorted({key[i]["dim"] + "/" + key[i]["task_id"] for i in ids})

    diverge = [
        (i, [pol[n].get(i, "MISSING") for n in names])
        for i in ids
        if len({pol[n].get(i) for n in names}) > 1
    ]
    print(
        f"cross-policy divergence: {len(diverge)}/{len(ids)}\n"
    )

    for name in names:
        fix = defaultdict(lambda: [0, 0])
        for i in ids:
            k = key[i]
            fix[(k["model"], k["dim"] + "/" + k["task_id"])][0] += (
                1 if pol[name].get(i) == "PASS" else 0
            )
            fix[(k["model"], k["dim"] + "/" + k["task_id"])][1] += 1
        print(f"--- {name} ---")
        for t in tasks:
            row = f"  {t:36s} "
            for m in models:
                p, n = fix[(m, t)]
                row += f"{m.split(':')[0][:9]:>9s}:{int(p / n * 100) if n else 0:>3d}% "
            print(row)
        print()

    if diverge:
        print("policy-divergent items:")
        for i, vs in diverge:
            k = key[i]
            print(
                f"  {k['model']:32s} {k['dim']}/{k['task_id']:22s} s{k['sample']} s/l/h={vs}"
            )


if __name__ == "__main__":
    main()
