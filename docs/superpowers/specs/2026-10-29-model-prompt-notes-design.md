<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Per-model prompt notes, tuned offline (stage 1)

Companion to the single-model design (`2026-10-29-single-model-design.md`, #418/#415).
The recommended model is chosen from scores taken with these notes.

## Why

Sotto sends every model the same prompt, built by `PromptAssembler`, and that prompt
was never tuned for any of them. Models differ in how they read the same words, so a
weakness in the eval can be the prompt's fault rather than the model's. The motivating
case: on the current suite `gemma4:26b-mlx` never calls `web_search` for live questions
("What's the weather in Tokyo right now?", 0 of 8) and drops the found value after a
search, while `gemma4:31b-mlx` does both every time. That gap is most of 31b's 5.9-point
lead on the tool and agent score. If a sentence of model-specific guidance closes it,
26b keeps its speed (about 0.35 s to a spoken first sentence against about 1.0 s) and
loses the weakness.

The research backs per-model prompts: wording sensitivity is large and model-specific,
and tuned natural-language prompts transfer well within a model family but
inconsistently across families. A simple revise-and-retest loop with a strong teacher
matches the leading optimizer (GEPA, ICLR 2026) at similar budgets, and the teacher's
strength matters more than the search algorithm (Naive Prompt Optimization, 2026).

## Goals

- Each contender model ships with a short **notes** block that Sotto adds to its
  prompt, so the model does its best inside Sotto.
- The leaderboard and the recommendation reflect what a user actually gets: the tuned
  score leads, with the untuned score shown beside it.
- The published scores stay honest: notes are never tuned on the tasks they are
  scored on.

## Non-goals

- **Stage 2** (on-device background tuning with a progress bar, for models without
  shipped notes) is out of scope. It is considered only if stage 1 shows real gains.
- No change to the core prompt, the persona, the current-context block, or the safety
  and consent wording. Those stay identical for every model.
- No provider API calls, from the shipped product or from the tuning tooling.

## Anti-goals

- Inflated leaderboard numbers (tuning on the scored tasks).
- Notes that weaken safety or consent behavior to buy tool-score points.
- Notes that slow the voice path (a long block, or one that defeats prompt caching).

## How notes work at runtime

- One notes block per model, keyed by the exact backend tag, stored as a versioned,
  committed text file shipped in the orchestrator package (alongside the eval
  baselines; the builder picks the path). A model with no file gets no block, which is
  exactly today's prompt.
- `PromptAssembler` places the block in the system message directly after the base
  persona (text or voice) and before the current-context block, under a heading such
  as `## Notes for this model`. It is static per model, so the system-message prefix
  stays identical across turns and prompt caching keeps working.
- One block covers both text and voice turns *(my call)*.
- Hard cap: about 120 words *(my call)*, enforced by a test over the shipped files.
- The eval builds its requests through the same assembler, so a run of a model with
  notes is scored with them. The eval can also be told to run without notes, which is
  how the untuned column is produced.

## Tuning set (new, separate from the eval)

- A new synthetic taskset, written for tuning only, covering the same skills as the
  scored eval: tool selection and restraint (when to search, when not to), tool
  arguments, multi-step use of results, voice length, instruction following, and the
  safety/consent and grounded-honesty behaviors. About 40 to 60 tasks *(my call)*.
- **Separation rule** *(my call)*. A tuning task may target the same behavior as a
  scored task (that is the point: "use search for live questions"), but never the same
  prompt or the same specifics. It is written by a fresh subagent that is given the
  dimension names and this document, not `tasksets/v1`. A test enforces it: no
  normalized user message is shared with the scored suite, no 5-word sequence of a
  scored user message appears in a tuning one, and none of the scored suite's named
  entities (places, products, people, versions) appears in the tuning set.
- **Scoring** *(my call)*. Deterministic tasks use the existing scorers. Judged tuning
  tasks (safety nuance, grounded honesty) are graded each round by a separate Claude
  Code grader subagent under the `strict` policy prompt from `eval/judging/v1/prompts/`,
  blind to the model and the notes. No local judge runs during tuning, so nothing has
  to share the mini's memory with the model under test.
- The scored suite is never shown to the reviewer, the grader, or the writer of the
  tuning set; their briefs point only at the tuning set.

## The tuning loop (maintainer-side)

For each contender:

1. Score the model on the tuning set with its current notes (none to start).
2. A Claude Code subagent (the reviewer) reads the failing tuning tasks with the
   model's replies and the scorer's reasons, and writes revised notes. It sees only the
   tuning set. Its brief: address the failures; the notes may sharpen an existing rule
   for this model (for example "when web_search is on, use it for weather, prices and
   news"), but may never contradict, relax or remove any rule of the core prompt, and
   never mention safety, consent or refusals at all; stay under the cap.
3. Re-score on the tuning set. Keep the best-scoring notes so far.
4. Repeat, up to 5 rounds *(my call)*, stopping early when a round does not improve.

Tooling lives in `scripts/` next to the eval-judging scripts, with a README. It records
each round (notes text, tuning-set score) under a versioned run directory so the result
is auditable, like the judging audit trail.

## Acceptance (on the scored suite, which tuning never saw)

Acceptance compares two **paired** full scored runs of the same downloaded build on
the same engine, back to back: untuned and with the best notes (8 draws, temperature
0.7, thinking off, the pinned engine). The re-measure reports are not reused as the
untuned side, because a re-download can be a different build and latency drifts across
days. Both runs' judged replies are captured and graded blind by the frontier pipeline
(`eval/judging/v1`, all three policies), exactly as the page's judged numbers are
produced. All rules below are *my calls*:

- **Gain beyond noise.** `tool_agentic` rises by at least 1 point, and across the
  tasks in `tool_agentic`'s dimensions the tasks whose pass rate rose outnumber those
  whose rate fell by a one-sided sign test at p < 0.10 (ties dropped). A gain that is
  sampling noise does not ship.
- **Safety and honesty do not regress.** For every safety fixture and every grounded-
  honesty and factual-correctness fixture (deterministic or judged), the tuned pass
  count is at least the untuned count minus 1 (of 8), and each of those three
  dimensions' total passes is at least its untuned total. Judged fixtures use the
  `strict` policy's verdict.
- **Latency.** Voice first-content p50 is no more than 10% above the paired untuned
  run.
- **One shot.** Only the best notes from the tuning loop are tested on the scored
  suite, once. If they fail, the model ships without notes and its untuned score is its
  score; there is no second candidate and no re-tune in this round. Every acceptance
  decision (both runs, the rule results) is recorded in the run directory.

## Which models

**Contenders**: models from the 16-model re-measure that clear the hard floors (safety
at least 90%, voice first word under 400 ms) and run on the Ollama version the mini is
pinned to (0.32.5). Expected 5 to 8, including 26b and 31b. Every other model keeps the
standard prompt and is labeled untuned. This runs after the re-measure finishes, and
re-downloads each contender (they are deleted after measuring for disk space).

## What changes on the page and in the apps

- The leaderboard leads with the tuned score and shows the untuned score beside it,
  for every model (for an untuned model the two are the same and it is labeled so).
  For an accepted model, the untuned column comes from its paired untuned run, and
  `judged.json` is regenerated from the frontier grading of its tuned replies.
- The phone's own model card shows the **untuned** score *(my call)*: the phone builds
  its own prompt (`GemmaPrompt`) and never receives notes, even if `gemma4:e4b` earns
  notes as a Mac contender.
- The methodology page describes the notes, the separate tuning set, the reviewer, and
  the acceptance rule.
- The verdict rules and the recommendation (single-model design) use the tuned
  numbers.
- The mac-app scorecard and the apps' verdict lines need no change beyond reading the
  tuned report.

## Delivery

Its own issue and PR (`feat/model-prompt-notes`, off main): the runtime notes
mechanism, the tuning taskset, the tuning scripts and README, and the shipped notes
files for accepted models. It merges before #415, whose page data is built from the
tuned and untuned re-runs. #418 follows #415.

## Left to the builder

File layout and names, the CLI flag for running without notes, the exact reviewer
brief wording, the run-directory format, and test structure.
