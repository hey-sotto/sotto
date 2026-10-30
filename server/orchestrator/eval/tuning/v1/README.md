<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Prompt-notes tuning runs (v1)

Each tuned model has one run directory here, written by
[`scripts/prompt_notes_tune.py`](../../../../../scripts/prompt_notes_tune.py). The
commands, the grader and reviewer subagent prompts, and the memory and disk rules for
the mini are in [`scripts/README-prompt-notes.md`](../../../../../scripts/README-prompt-notes.md).

The taskset the loop runs is `tuning-v1`
(`src/orchestrator/eval/tasksets/tuning-v1/`). The briefs in this directory are the
inputs to the two subagents: `writer-brief.md` for the taskset writer,
`reviewer-brief.md` for the notes reviewer. `scorer-catalog.md` describes the fixture
format.

## Run directory

`runs/<stem>/`, where `<stem>` is `notes_file_name(tag)` without `.txt`.

| File | Contents |
|---|---|
| `model.json` | `tag`, `canonical_tag`, `digest` (from `/api/tags`), `engine` (from `/api/version`), `host`, `started_at`. Every `run` checks `digest` and `engine` against it. |
| `core_prompt.md` | Sotto's core prompt as the reviewer reads it. |
| `rounds.json` | One round record per scored round: `round`, `notes_sha256`, `score`, `guarded_passes`, `eligible`. |
| `best.json` | `round`, `notes_sha256`, `score` of the best eligible round. |
| `round-N/notes.txt` | The notes the round ran with. Empty in round 0. |
| `round-N/report.json` | The deterministic report, with every draw kept. |
| `round-N/capture.out` | The judged fixtures' replies in the capture line format. |
| `round-N/grade/blind_items.json` | The shuffled, model-free set the grader sees. |
| `round-N/grade/key.json` | Opaque item id to model label, dimension, task id and draw. Never shown to the grader. |
| `round-N/grade/verdicts_strict.jsonl` | The grader's output, one JSON object per item. |
| `round-N/score.json` | The round record. |
| `round-N/failures.md` | The failing tasks, replies and scorer reasons the reviewer reads. |

## Protocol in brief

Round 0 runs with no notes. Each later round runs the reviewer's latest notes. A round
scores as the mean task pass rate over the deterministic and judged fixtures
(4 draws each, temperature 0.7, seed 7, thinking off, on the model being tuned). The loop makes at
most 5 revisions, stops early when a round does not beat the best so far, and keeps
the best eligible round.
