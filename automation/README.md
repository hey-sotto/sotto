# sotto autonomous engine

This directory is the control surface for running sotto's roadmap autonomously.
Each issue goes through the pipeline in [`playbook.md`](playbook.md); the local
runner drains ready issues back to back until none remain or a limit is hit. All
state lives in GitHub and git, so any run resumes where the last one left off.

## Pieces

- **`STATE.json`** is the kill switch and pointer. `paused: true` stops all
  autonomous work. `active_milestone` names the phase the engine drains. Edit this
  file (via a PR) to pause, resume, or move to the next phase.
- **`next_issue.py`** is the deterministic selector. It reads `STATE.json`, then
  classifies the milestone's open issues into ready / blocked / reserved by parsing
  their dependency notes and checking whether each dependency is closed or
  `status:done`. Comment-borne dependency notes count only from trusted
  logins (`allowed_dep_authors()`): the `SOTTO_DEP_AUTHORS` env var (comma list) if set,
  else the authenticated `gh` user plus collaborators with write access, else the
  owner's login from `REPO`. An empty set ignores every comment and warns once. Body
  lines always count, so only labelled milestone issues should carry deps. It never picks a `status:needs-human` or in-flight issue.
- **`playbook.md`** is the exact per-issue procedure (claim, TDD, review, gate, PR,
  auto-merge into the integration branch, log, unblock).

## Drivers

Same playbook, two ways to run it:

- **Foreground**: ask Claude in a session to "run the engine on the next issue."
  You watch it live; it is bounded by your current session.
- **Local runner (`run_engine.sh`, unattended)**: drains issues back to back, one
  Claude call per issue, until the ready queue is empty, a session/usage limit is
  hit, or a step fails. `launchd` fires it every 2 hours purely as a retry
  heartbeat, so after a limit the next firing resumes draining once the limit has
  reset. It self-heals stale state at the start of each run and no-ops while
  `STATE.json` is paused. Cap per invocation: `SOTTO_MAX_ISSUES_PER_RUN` (default 25).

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

## Promoting a finished phase

A milestone branch goes to `main` when its milestone is complete: every open issue in
it is `status:done` (merged into the branch, waiting only on the promotion that closes
it) or an epic whose sub-issues are all finished.

```bash
bash automation/promote_milestone.sh --all        # readiness of every open milestone
bash automation/promote_milestone.sh 7 --dry-run  # print the PR body, change nothing
bash automation/promote_milestone.sh 7            # open the promotion PR
```

The script refuses to open the PR while anything else is still open, listing exactly
what blocks it. When it does open one, the body carries `Closes #N` for every finished
issue, so merging closes the phase in one go. Merging stays a human action: `--auto`
enables auto-merge once the required checks pass, and `--force` promotes a branch whose
milestone still has a tail (that tail is left out of the `Closes` list and stays open).

Nothing here merges to `main` on its own; the promotion PR is still the review point.
