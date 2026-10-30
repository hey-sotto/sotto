<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Frontier-judge pipeline

Reproducible LLM-as-judge grading of a model's judged-task replies by a distinct
frontier judge (Claude, run as Claude Code subagents). Methodology, prompts, and the committed v1
result live in [`server/orchestrator/eval/judging/v1/`](../server/orchestrator/eval/judging/v1/README.md).
Generate-once, judge-many: replies are dumped once and graded from the file, so
re-judging never re-runs a model.

## Steps

Run from `server/orchestrator` (the `uv` env with the `orchestrator` package):

```bash
# 1. Dump the model's judged-task replies (thinking off, real prompt assembler).
#    Gemma models need an engine where think:false works (see ollama/ollama#17823);
#    a newer model under test may need a newer engine. Capture each on its own engine.
uv run python ../../scripts/eval_judging_capture.py \
    --host http://localhost:11434 --samples 2 \
    --out /tmp/cap_gemma.out gemma4:26b-mlx gemma4:31b-mlx gemma4:e4b
#
#    A model's shipped prompt notes ride in the prompt by default. For a paired
#    untuned/tuned capture of one model, give each run its own header with --label
#    (one model per run) and pick the notes: --no-prompt-notes for the untuned side,
#    --prompt-notes-file PATH for a candidate (validated first). --taskset picks the
#    fixture version (default v1).
uv run python ../../scripts/eval_judging_capture.py \
    --host http://localhost:11434 --samples 8 --label gemma4:26b-mlx#untuned \
    --no-prompt-notes --out /tmp/cap_untuned.out gemma4:26b-mlx

# 2. Build the BLIND, shuffled grading set (opaque ids, no model names).
#    The capture header label is what the key records as the item's model.
uv run python ../../scripts/eval_judging_prepare.py --out-dir /tmp/grade /tmp/cap_*.out

# 3. Grade /tmp/grade/blind_items.json under each policy with a judge DISTINCT from
#    every model under test. We use three Claude Code subagents, one per
#    policy prompt in server/orchestrator/eval/judging/v1/prompts/{strict,lenient,
#    holistic}.md, each writing JSONL {id, analysis, verdict, score}:
#      strict   -> /tmp/grade/verdicts_strict.jsonl
#      lenient  -> /tmp/grade/verdicts_lenient.jsonl
#      holistic -> /tmp/grade/verdicts_holistic.jsonl
#    (This step is the judge; it is done via Claude Code, not a repo script, so no
#    provider API is called. Any judge distinct from the graded models works.)

# 4. Reliability: cross-policy divergence (NOT identical-prompt re-sampling).
python ../../scripts/eval_judging_compare.py --grade-dir /tmp/grade

# 5. Optional local-judge column: grade the SAME saved replies with the shipped
#    ModelJudge. It never runs the model under test, so the judge and that model need
#    not be resident together (on a 48 GB mini they do not fit side by side). Models in
#    the judge's own family are skipped.
uv run python ../../scripts/eval_judging_local.py \
    --host http://localhost:11434 --judge-model gemma4:26b-mlx \
    --out-dir /tmp/local /tmp/cap_*.out

# 6. Refresh the committed judged.json the model-evaluations page renders from. The
#    summary (uniform, policy-dependent fixtures, the note) is computed from the
#    verdicts, so a re-run can contradict an earlier one.
python ../../scripts/eval_judging_build.py \
    --grade-dir /tmp/grade --graded-at 2026-10-28 --frontier-judge claude-opus-5-5 \
    --out eval/judging/v1/judged.json \
    --local-json /tmp/local/*.json
```

Key points, and why: the judge must be a **different family** from every model under
test (no self-preference); grading is **blind**; reliability is measured by
**cross-policy** agreement, because three identical-prompt graders agreeing only
measures sampling noise. See the methodology README for the full rationale and the v1
findings (safety floor robust; brevity verdict policy-dependent; the judged axis is a
floor check, not a ranking).

## Refresh the reports, the comparison, and the pages

Each committed report carries the verdict its `comparison.json` row gives it. A run never
computes one (`sotto-eval` writes `"verdict": null`), and rebuilding `comparison.json` can
move a model's verdict, so after adding or replacing a report under `eval/baselines/v1/` or
`eval/comparison/v1/untuned/`, refresh in this order from `server/orchestrator`:

```bash
# 1. Convert any pre-#418 report (tiers_run, no verdict) and restamp every verdict.
uv run python ../../scripts/eval_convert_reports.py eval/baselines/v1 eval/comparison/v1/untuned
# 2. Rebuild comparison.json from the reports.
uv run python -m orchestrator.eval.comparison_build
# 3. Restamp again, so every report carries the rebuilt row's verdict.
uv run python ../../scripts/eval_convert_reports.py eval/baselines/v1 eval/comparison/v1/untuned
# 4. Regenerate the evaluations pages.
uv run python -m orchestrator.eval.pagegen --out-dir ../../docs
```

Both converter runs are idempotent and rewrite a file only when it changes; an untuned
report always keeps a null verdict. `tests/eval/test_baseline_artifacts.py` fails the gate
when a report's verdict differs from its comparison row.
