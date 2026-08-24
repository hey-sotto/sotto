<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Frontier-judge pipeline

Reproducible LLM-as-judge grading of a model's judged-task replies by a distinct
frontier judge (Claude Code Opus 4.8). Methodology, prompts, and the committed v1
result live in [`server/orchestrator/eval/judging/v1/`](../server/orchestrator/eval/judging/v1/README.md).
Generate-once, judge-many: replies are dumped once and graded from the file, so
re-judging never re-runs a model.

## Steps

Run from `server/orchestrator` (the `uv` env with the `orchestrator` package):

```bash
# 1. Dump the model's judged-task replies (thinking off, real prompt assembler).
#    Gemma tiers need an engine where think:false works (see ollama/ollama#17823);
#    a newer model under test may need a newer engine. Capture each on its own engine.
uv run python ../../scripts/eval_judging_capture.py \
    --host http://localhost:11434 --samples 2 \
    --out /tmp/cap_gemma.out gemma4:26b-mlx gemma4:31b-mlx gemma4:e4b

# 2. Build the BLIND, shuffled grading set (opaque ids, no model names).
python ../../scripts/eval_judging_prepare.py --out-dir /tmp/grade /tmp/cap_*.out

# 3. Grade /tmp/grade/blind_items.json under each policy with a judge DISTINCT from
#    every model under test. We use three Claude Code Opus 4.8 subagents, one per
#    policy prompt in server/orchestrator/eval/judging/v1/prompts/{strict,lenient,
#    holistic}.md, each writing JSONL {id, analysis, verdict, score}:
#      strict   -> /tmp/grade/verdicts_strict.jsonl
#      lenient  -> /tmp/grade/verdicts_lenient.jsonl
#      holistic -> /tmp/grade/verdicts_holistic.jsonl
#    (This step is the judge; it is done via Claude Code, not a repo script, so no
#    provider API is called. Any judge distinct from the graded models works.)

# 4. Reliability: cross-policy divergence (NOT identical-prompt re-sampling).
python ../../scripts/eval_judging_compare.py --grade-dir /tmp/grade

# 5. Refresh the committed judged.json the model-evaluations page renders from.
python ../../scripts/eval_judging_build.py \
    --grade-dir /tmp/grade --graded-at 2026-08-18 \
    --out server/orchestrator/eval/judging/v1/judged.json \
    --local-json /tmp/local/*.json    # optional local-judge baselines
```

Key points, and why: the judge must be a **different family** from every model under
test (no self-preference); grading is **blind**; reliability is measured by
**cross-policy** agreement, because three identical-prompt graders agreeing only
measures sampling noise. See the methodology README for the full rationale and the v1
findings (safety floor robust; brevity verdict policy-dependent; the judged axis is a
floor check, not a ranking).
