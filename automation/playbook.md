# SOTTO autonomous engine playbook

This is the exact procedure the engine runs for ONE issue per invocation, whether
driven by a foreground session or the scheduled cron routine. It is intentionally
one issue per run so that hitting a usage limit mid-run loses at most one issue's
progress, and the next run resumes from GitHub state.

All state lives in GitHub and git. No step relies on session memory.

**Local-runner split.** When driven by `run_engine.sh`, the Claude agent performs
the creative steps only (select, claim, branch, TDD, review, commit, write the PR
body) and then writes a handoff file `.git/engine-handoff.json`. The shell wrapper,
in plain bash with no permission layer, performs the mechanical remainder (push,
open the PR, wait for CI, auto-merge into the integration branch, relabel
`status:done`, append the Decision Log note, unblock dependents). So in that mode
the agent does steps 2 to 7 below and stops; the wrapper does steps 8 to 10. A
foreground human-driven run can do all steps directly.

## 0. Guardrails (read first, every run)

Stop and hand off to a human (do NOT attempt) for anything on the always-stop list:
spending money, buying or configuring hardware, publishing anything public,
handling or rotating real secrets, irreversible deletes, and the final merge of a
`milestone/phase-N` branch into `main`. Issues that require these are labeled
`status:needs-human` and the selector already skips them.

Never push to `main`. Never auto-merge into `main`. Auto-merge only into the
`milestone/phase-N` integration branch, and only on a green gate.

## 1. Select work

```
git fetch origin && git checkout main && git pull --ff-only
python automation/next_issue.py            # -> {"paused":...,"next":{number,title}}
```

If `paused` is true or `next` is null, stop: there is nothing to do. Optionally run
`python automation/next_issue.py --sync-labels` first to reconcile blocked vs
status:ready labels after recent merges.

Let `N` be the selected issue number and `PHASE` its milestone's branch
(`milestone/phase-0`, `milestone/phase-1`, ...).

## 2. Claim (atomic)

```
gh issue edit N --add-label status:in-progress --remove-label status:ready
```

If the issue is already `status:in-progress` (another runner has it), reselect.
This label flip is the lock that lets multiple runners cooperate.

## 3. Branch

```
git checkout PHASE && git pull --ff-only origin PHASE   # create from main if absent
git checkout -b feat/<slug>-N
```

## 4. Read the contract

Read the issue body (Goal, Acceptance criteria, Depends on, Spec) and every
`docs/specs/*.md` it links. The acceptance criteria are the definition of done.
When the issue and a spec disagree, the spec wins; note the reconciliation.

## 5. Implement test-first (TDD)

For each acceptance criterion: write a failing test, watch it fail for the right
reason, write the minimal code to pass, refactor green. No production code without a
failing test first. Follow CLAUDE.md conventions (uv, ruff, Google-style docstrings,
modern typing, no em dashes).

## 6. Verify the gate

```
cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest
```

(Run the relevant component gate; for app/mac-app use their gradle/swift gates.) The
gate must be green and the output pristine.

If any new files were added, stamp their license headers before committing:

```
python scripts/license_headers.py --apply
```

The `test_license_headers` check enforces a per-file AGPL-3.0 header but only over
tracked files, so a local `pytest` run before `git add` passes while CI (which sees
the committed files) fails. The tool is idempotent and preserves shebangs, so it is
safe to run every time.

## 7. Adversarial self-review

Spawn an independent reviewer (the code-reviewer agent) against the diff and the
governing spec. Treat findings with rigor: verify each, fix the real ones test-first,
push back in writing on the wrong ones. Re-run the gate.

## 8. Open the PR

```
gh pr create --base PHASE --head feat/<slug>-N \
  --title "<type>(<scope>): <summary> (#N)" --body-file <writeup>
gh pr edit <pr> --add-assignee doyled-it --add-label <area/type/test labels>
```

The PR body must include: a "Closes #N" line, a testing section with the gate output,
and any deliberate spec deviation. The `Closes #N` fires only when the phase branch
later reaches `main`, which is correct.

## 9. Gate the PR and auto-merge into the integration branch

Wait for CI on the PR. On green:

```
gh pr merge <pr> --squash --delete-branch
```

On red, fix forward (back to step 5) until green. Do not merge red.

## 10. Record and close out

- Mark the issue done: `gh issue edit N --remove-label status:in-progress --add-label status:done` (it stays open until the phase reaches main).
- Append every non-trivial decision to the milestone Decision Log issue with a `REVIEW` flag where it deserves human eyes.
- `python automation/next_issue.py --sync-labels` to unblock anything that depended on N.

## 11. Blocker handling

If the issue cannot be finished autonomously (needs hardware, an account, a secret,
a taste call, or it turns out to depend on unfinished work): relabel
`status:needs-human` (or re-add `blocked` with a note), comment the reason and what a
human must do, log it, and return to step 1 for the next issue. Never fake a passing
test for something that physically requires hardware (`test:hardware`) or a human
(`test:manual`).

## 12. Milestone completion

When the selector reports no `ready` and no `blocked` (only `reserved` needs-human
issues remain), stop and notify the human: open the single `milestone/phase-N -> main`
PR for their review, and summarize the Decision Log `REVIEW` items. Promoting to
`main` is a human action.
