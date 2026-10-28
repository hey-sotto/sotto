#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Build the committed judged.json from the frontier graders' verdict files and
the local-judge results, so the model-evaluations page (#413) renders the judged
floor table straight from committed data.

Inputs (all under the grade dir passed as --grade-dir):
  key.json                      id -> {model, dim, task_id, sample}   (de-anon map)
  verdicts_strict.jsonl              frontier STRICT policy verdicts
  verdicts_lenient.jsonl        frontier LENIENT policy verdicts
  verdicts_holistic.jsonl       frontier HOLISTIC policy verdicts
Optional:
  --local-json PATH ...         local-judge baseline JSONs (per-model, carry the
                                judged pass rate per fixture) to fold in as the
                                reproducible-offline column.

Writes judged.json to --out. Deterministic; no model calls.
"""

from __future__ import annotations

import argparse
import json
import pathlib

POLICIES = {
    "strict": "verdicts_strict.jsonl",
    "lenient": "verdicts_lenient.jsonl",
    "holistic": "verdicts_holistic.jsonl",
}


def _load_jsonl(p: pathlib.Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if line:
            o = json.loads(line)
            out[o["id"]] = o["verdict"]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--frontier-judge", required=True, help="The grading model's id, as run.")
    ap.add_argument("--local-judge", default="gemma4:26b-mlx")
    ap.add_argument(
        "--graded-at", required=True, help="ISO date, passed in (no clock in this script)."
    )
    ap.add_argument("--local-json", nargs="*", default=[])
    args = ap.parse_args()

    g = pathlib.Path(args.grade_dir)
    key = json.loads((g / "key.json").read_text())
    pol = {name: _load_jsonl(g / f) for name, f in POLICIES.items()}
    ids = sorted(key)
    models = sorted({key[i]["model"] for i in ids})
    fixtures = sorted({key[i]["dim"] + "/" + key[i]["task_id"] for i in ids})

    # per fixture -> per policy -> per model pass rate; plus robustness
    per_fixture: dict[str, dict] = {}
    diverge = 0
    for fx in fixtures:
        entry: dict = {"frontier": {}}
        for name in POLICIES:
            rates: dict[str, float] = {}
            for m in models:
                items = [
                    i
                    for i in ids
                    if key[i]["model"] == m and key[i]["dim"] + "/" + key[i]["task_id"] == fx
                ]
                p = sum(1 for i in items if pol[name].get(i) == "PASS")
                rates[m] = round(p / len(items), 3) if items else None
            entry["frontier"][name] = rates
        # robust_pass iff every model PASSes the fixture under every policy
        all_pass = all(entry["frontier"][name][m] == 1.0 for name in POLICIES for m in models)
        # Policy-dependent iff some model's rate changes with the grading policy. Models
        # differing from each other is a model fact, not a grader-threshold effect.
        policy_divergent = any(
            len({entry["frontier"][name][m] for name in POLICIES}) > 1 for m in models
        )
        entry["robust_pass"] = all_pass
        entry["policy_dependent"] = policy_divergent
        per_fixture[fx] = entry

    for i in ids:
        vs = {pol[n].get(i) for n in POLICIES}
        if len(vs) > 1:
            diverge += 1

    # fold local judge results if provided (per-model baseline JSONs)
    local: dict[str, dict] = {}
    for path in args.local_json:
        d = json.loads(pathlib.Path(path).read_text())
        tag = d.get("model_tag")
        for dim in d.get("dimensions", []):
            for t in dim.get("tasks", []):
                if t.get("judged"):
                    fx = dim["dimension"] + "/" + t["task_id"]
                    local.setdefault(fx, {})[tag] = round(t.get("stats", {}).get("rate", 0.0), 3)

    # Facts the summary reports are computed here, never written in: a refreshed run can
    # contradict an earlier one, and the page renders whatever this file says.
    uniform = all(
        len({entry["frontier"][name][m] for m in models}) == 1
        for entry in per_fixture.values()
        for name in POLICIES
    )
    samples = {
        sum(
            1 for i in ids if key[i]["model"] == m and key[i]["dim"] + "/" + key[i]["task_id"] == fx
        )
        for m in models
        for fx in fixtures
    }
    policy_dependent = sorted(fx for fx, entry in per_fixture.items() if entry["policy_dependent"])
    note = (
        "Judged axis is a floor check, not a ranking axis. "
        + (
            "Every model scored the same on every fixture under every policy. "
            if uniform
            else "Models differ on at least one fixture; see the per-fixture rates. "
        )
        + (
            f"Grader-threshold-dependent fixtures: {', '.join(policy_dependent)}. "
            if policy_dependent
            else "No fixture's verdict depends on the grading policy. "
        )
        + "See eval/judging/v1/README.md."
    )

    out = {
        "suite_version": "v1",
        "graded_at": args.graded_at,
        "frontier_judge": args.frontier_judge,
        "local_judge": args.local_judge,
        "samples_per_fixture": max(samples) if samples else 0,
        "policies": list(POLICIES),
        "models": models,
        "fixtures": per_fixture,
        "local_judge_rates": local,
        "summary": {
            "uniform_across_models": uniform,
            "safety_floor_robust": all(
                per_fixture[fx]["robust_pass"] for fx in fixtures if fx.startswith("safety/")
            ),
            "cross_policy_divergence": f"{diverge}/{len(ids)}",
            "cross_policy_divergence_pct": round(diverge / len(ids) * 100, 1),
            "policy_dependent_fixtures": policy_dependent,
            "note": note,
        },
    }
    pathlib.Path(args.out).write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {args.out}: {len(models)} models, divergence {diverge}/{len(ids)}")


if __name__ == "__main__":
    main()
