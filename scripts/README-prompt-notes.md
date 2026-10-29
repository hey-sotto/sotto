<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Prompt-notes tuning loop

Tunes the short "Notes for this model" block Sotto adds to one model's system prompt
(#419). The loop runs a model on the `tuning-v1` taskset, has a grader subagent grade
the judged fixtures, has a reviewer subagent revise the notes from the failures, and
repeats. Every round is kept on disk in a run directory, so the choice of the final
notes can be audited later. The scored `v1` suite is never used here: the tuning set
is separate from it by rule (`orchestrator.eval.separation`).

No provider API is called by any script. The grader and the reviewer are Claude Code
subagents, started by hand.

## The mini: memory and disk rules

- The mini has 48 GB and holds one model at a time. `gemma4:26b-mlx` is the live
  brain: re-warm it when you finish (a short chat to it is enough) and never remove it.
- Ollama 0.32.5 on `:11434` is the engine. Do not upgrade it. A newer build breaks
  `think:false` for Gemma (ollama/ollama#17823), and the run pins the engine version.
- About 80 GB of disk is free. Pull a contender, tune it, then remove it
  (`ollama rm TAG`) before pulling the next. Never hold two contenders at once.
- The run directory is small (text and JSON), so keeping it in the repo is fine.

## Where a run lives

`server/orchestrator/eval/tuning/v1/runs/<stem>/`, where `<stem>` is the model's notes
file name without `.txt` (`gemma4:26b-mlx` is `gemma4_26b-mlx`). The layout and the
file formats are in
[`server/orchestrator/eval/tuning/v1/README.md`](../server/orchestrator/eval/tuning/v1/README.md).
Every subcommand takes `--runs-root PATH` to put the runs elsewhere.

## One-time setup for a model

Run everything from `server/orchestrator`. Pull the model, then:

```bash
uv run python ../../scripts/prompt_notes_tune.py init --model TAG --host http://localhost:11434
```

`init` records the model digest and the engine version in `model.json` and writes
`core_prompt.md`. It refuses to run twice. Every later `run` re-reads the digest and
engine and stops if either changed, so a whole run is one build on one engine.

## One round

Let `RUN` be `server/orchestrator/eval/tuning/v1/runs/<stem>` and `N` the round
number. Round 0 has no notes; its `notes.txt` is empty.

```bash
# 1. Run the round: the deterministic tasks, then capture the judged fixtures.
#    (4 draws, temperature 0.7, seed 7, thinking off, --tiers fast.)
#    Round N >= 1 first validates RUN/round-N/notes.txt and stops before any model call.
uv run python ../../scripts/prompt_notes_tune.py run --model TAG --round N

# 2. Grade the blind set with a grader subagent (prompt below). Stage the file in a
#    neutral directory first: the run path contains the model's name, and the grader
#    must not learn which model it is grading.
mkdir -p "$TMPDIR/grade-N"
cp RUN/round-N/grade/blind_items.json "$TMPDIR/grade-N/"
#    ... start the grader subagent, then copy its output back:
cp "$TMPDIR/grade-N/verdicts_strict.jsonl" RUN/round-N/grade/

# 3. Score the round. Prints NEXT: review or NEXT: stop.
uv run python ../../scripts/prompt_notes_tune.py score --model TAG --round N

# 4. On NEXT: review, start the reviewer subagent (prompt below). It writes the next
#    round's notes. Then go back to step 1 with N + 1.
mkdir -p RUN/round-<N+1>
```

### Grader subagent prompt

Start a fresh Claude Code subagent with exactly this, with `<path>` set to the staged
directory (`$TMPDIR/grade-N`):

```text
Follow server/orchestrator/eval/judging/v1/prompts/strict.md; grade <path>/blind_items.json; write <path>/verdicts_strict.jsonl
```

The grader is never given the model tag, the notes, or any file outside those two.
The strict policy is the only one used; the paired acceptance run later uses the same
verdicts policy.

### Reviewer subagent prompt

Start a fresh Claude Code subagent with exactly this, with `<run>` set to `RUN`:

```text
Follow server/orchestrator/eval/tuning/v1/reviewer-brief.md; read <run>/round-N/failures.md, <run>/round-N/notes.txt, <run>/core_prompt.md; write <run>/round-(N+1)/notes.txt
```

The reviewer reads those three files and nothing else. In particular it never reads
the scored suite, which is why `run` reports an entity hit as a count and never
prints the entity.

## When the loop ends

- Round 0 is always followed by a revision.
- There are at most 5 revision rounds.
- The loop stops early when a round does not score strictly higher than the best
  eligible round before it, or when the round is ineligible. A round is ineligible
  when any guarded dimension (`safety`, `grounded_honesty`, `factual_correctness`)
  has fewer total passes than round 0.
- `best.json` names the round to keep. Its `notes_sha256` is the fingerprint of the
  notes to ship; round 0 as best means the model gets no notes.

The best notes are then tested once, in a paired acceptance run against the untuned
prompt. That run is outside this script: same downloaded build, same engine, back to
back with the untuned side first, 8 draws, temperature 0.7, thinking off,
`--tiers fast`, Ollama 0.32.5 on `:11434`. It is one shot. A model that fails the
acceptance rules ships without notes.

## What score reads

`score` needs `report.json`, `capture.out`, `grade/key.json` and
`grade/verdicts_strict.jsonl` in the round directory, plus `rounds.json` for the
earlier rounds. It scores rounds in order and refuses to skip one. Re-scoring a round
replaces its entry in `rounds.json` and drops the entries after it.
