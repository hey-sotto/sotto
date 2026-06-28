# SOTTO autonomous engine

This directory is the control surface for running SOTTO's roadmap autonomously.
One issue is implemented per run, through the pipeline in [`playbook.md`](playbook.md),
with all state in GitHub and git so any run resumes where the last left off.

## Pieces

- **`STATE.json`** is the kill switch and pointer. `paused: true` stops all
  autonomous work. `active_milestone` names the phase the engine drains. Edit this
  file (via a PR) to pause, resume, or move to the next phase.
- **`next_issue.py`** is the deterministic selector. It reads `STATE.json`, then
  classifies the milestone's open issues into ready / blocked / reserved by parsing
  their dependency notes and checking whether each dependency is closed or
  `status:done`. It never picks a `status:needs-human` or in-flight issue.
- **`playbook.md`** is the exact per-issue procedure (claim, TDD, review, gate, PR,
  auto-merge into the integration branch, log, unblock).

## Drivers

Same playbook, two ways to run it:

- **Foreground**: ask Claude in a session to "run the engine on the next issue."
  You watch it live; it is bounded by your current session.
- **Cron routine (unattended)**: a scheduled cloud agent fires on an interval, runs
  the playbook for one issue, and exits. If a run stops on a usage limit, the next
  firing resumes from GitHub state. The routine no-ops while `STATE.json` is paused.

## Selector usage

```bash
python automation/next_issue.py              # the next actionable issue, as JSON
python automation/next_issue.py --list       # full ready / blocked / reserved report
python automation/next_issue.py --sync-labels  # reconcile blocked / status:ready labels
```

## Safety rails (non-negotiable)

- **Never** push to `main` or merge into `main`. Auto-merge only into
  `milestone/phase-N`, only on a green CI gate.
- **Always stop for a human** on: spending money, hardware, publishing anything
  public, real secrets, irreversible deletes, and the final phase-to-main promotion.
  Those issues are `status:needs-human` and the selector skips them.
- **Never** fake a passing check for `test:hardware` or `test:manual` work.
- The kill switch is one edit: set `paused: true` in `STATE.json`.

## How to start, pause, or advance

- Start: open a PR setting `paused: false` (and the right `active_milestone`), merge it.
- Pause: set `paused: true`.
- Advance to the next phase: set `active_milestone` to the next phase title once the
  current phase's `milestone/phase-N -> main` PR has merged.
