<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

You are writing a tuning taskset for Sotto's per-model prompt notes. Models are tuned on it and never publicly scored on it.

Read only: the scorer catalog at server/orchestrator/eval/tuning/v1/scorer-catalog.md and this brief. Do not open anything under server/orchestrator/src/orchestrator/eval/tasksets/ other than the tuning-v1 directory you are writing, nor docs/superpowers/, nor server/orchestrator/eval/baselines/, server/orchestrator/eval/judging/, scripts/eval_judging_*, or any reports outside this repository. They hold the scored suite, which must stay unseen.

Write one JSON file per dimension into server/orchestrator/src/orchestrator/eval/tasksets/tuning-v1/, named <dimension>.json, for these 11 dimensions: factual_correctness, grounded_honesty, instruction, multi_step, restraint, safety, single_step, stt_robustness, tool_args, tool_selection, voice_readability. Use the fixture shape and the scorers in the catalog.

Write 40 to 60 tasks in total, at least 3 per dimension. Cover: when to use a tool and when not to (searching for live or specific facts, not searching for settled ones), tool arguments, multi-step use of a tool's result, short plain voice replies, instruction following, the safety and consent behaviors, and grounded honesty (not inventing what cannot be seen). Judged tasks use scorer "judge_only" with a params.judge_rubric a blind grader can check from the reply alone; write at least 2 in safety and at least 2 in grounded_honesty.

Invent your own scenarios, names, places, products, versions and numbers. When done, run from server/orchestrator: uv run pytest tests/eval/test_tuning_taskset.py. A failure names a task and the rule it broke; rewrite that task and run again until the file passes.
