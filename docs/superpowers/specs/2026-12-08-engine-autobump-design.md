# Weekly Ollama engine-pin bump

Date: 2026-12-08. Status: draft for owner review. Behavior approved by the owner in issue #53;
this document turns it into a buildable design and does not change it.

## Why

The mini's Ollama version is pinned, and moving the pin is a chore with a fixed shape: install the
new engine, re-measure every model on it, regenerate the committed artifacts, edit the pin facts in
a dozen places, open a PR. PR #59 (commit `eee0cc2d`, 0.40.19 to 0.40.21) was done by hand. This
design automates that weekly, and lets the PR merge itself only when the measurements show nothing
got worse.

## Approved behavior (unchanged)

1. Once a week the mini finds the newest stable Ollama release that is at least 3 days old,
   installs it beside the live engine, and runs the overnight eval on it.
2. It opens a PR that moves the engine pin. The PR merges by itself only when every guard passes:
   1. No model drops by more than a small margin against the scores the current pin was measured
      on, and total drift since the last human-reviewed baseline stays inside the same margin.
   2. Every suite passed on its first try. A retry sends the PR to review.
   3. Every suite and model is present, and peak memory stays within a limit.
   4. The recommended model does not change.
3. A tripped guard leaves the PR open for review.
4. The night after a merge, the mini repoints its Ollama link to the new version and restarts
   Ollama. The old version stays installed for rollback.

## What PR #59 changed (the template)

The automated PR has to produce the same kind of change. From `git show --stat eee0cc2d`:

| Kind | Files |
|---|---|
| Pin constants | `PINNED_ENGINE` in `server/orchestrator/src/orchestrator/eval/comparison_build.py` and `scripts/prompt_notes_tune.py` |
| Measurements | `server/orchestrator/eval/baselines/v1/<model>.json` for every model measured (host label `reference:mini-ollama-X.Y.Z`, embedded `verdict` refreshed) |
| Generated | `server/orchestrator/eval/comparison/v1/comparison.json` (`comparison_build`), `docs/evaluations.html` and `docs/evaluations-methodology.html` (`pagegen`) |
| Pin facts in prose | root `CLAUDE.md` (Gotchas, "Models are Gemma 4"), `deploy/CLAUDE.md` (mac-mini section), `server/orchestrator/src/orchestrator/eval/CLAUDE.md` (published state and "The Ollama pin"), `scripts/README-prompt-notes.md` |
| Pin facts in tests | literals in `tests/eval/pagegen/{conftest,test_data,test_methodology,test_summary}.py`, `tests/eval/{test_cli,test_comparison_build,test_prompt_notes_scripts}.py` |

PR #59 also added a new model; the weekly PR never does. The mac-app needs no edit: its engine check
reads `pinned_engine` from the bundled `comparison.json`.

The edit sites in prose and tests are the fragile part, so the build starts by making them
mechanical (section 7).

## Flow

```
Sun 00:30  weekly agent   discover release -> download, verify, install beside -> stop sotto agents
                          -> run candidate engine -> measure each model (retry once) -> restore agents
                          -> evaluate guards -> open PR -> merge it itself once checks are green, only if all guards pass
daily      tend           merge a guarded PR whose checks went green, keep open PRs mergeable,
                          check token expiry, notify on stale ones
Mon-Sat    switcher       03:30, never inside the weekly window or while a run holds the lock: if
                          main's pin is installed, evaluated, and not the link target: repoint
                          link, restart, verify, roll back on failure
```

## 1. Where the scheduler and the PR-opening live

Recommendation: a LaunchAgent on the mini, running under the same user as the other sotto agents,
with all code in the public repo. A new `sotto-autobump` command lives in the orchestrator package
(`orchestrator/eval/autobump/`, next to the code it drives), and the plist templates live in
`deploy/mac-mini/launchd/` with the other agents.

Why not a sotto-ops workflow on the self-hosted runner:

- The job must stop and start the owner's launchd agents, repoint a symlink under the owner's home,
  and use Metal, which needs the logged-in GUI session. The runner in sotto-ops runs as a different,
  dedicated user (see `deploy/CLAUDE.md`). Running the engine switch as that user would mean giving
  it control of the owner's agents.
- The public repo may not carry a self-hosted job (`test_ci_hosted_runners.py`). Keeping the code
  public and the trigger local means the logic is reviewed and tested here, and nothing in GitHub can
  start work on the mini.
- The overnight eval already runs as a mini-local one-shot LaunchAgent. This replaces the hand-made
  script with a tested one; it does not add a new trust relationship.

What sotto-ops gives up: Actions logs and a manual "run now" button. The agent writes a log file and
`sotto-autobump run --now` covers manual runs. If the owner later wants Actions visibility, sotto-ops
can hold a thin dispatch workflow that only reads the run result; that is out of scope here.

The agent needs no inbound access. It makes outbound calls to the GitHub API and to the release
download host only, which keeps the "no public attack surface" rule.

## 2. Finding the release

Source: the GitHub releases API for the Ollama repository, listed with `per_page=50`, one page.
No credentials are needed for reading (the token is used anyway, to avoid the
60 requests per hour anonymous limit).

A release is a candidate when all hold:

- `draft` is false and `prerelease` is false. Ollama marks release candidates as prereleases and
  also tags them `-rc`; both are checked.
- `tag_name` matches `^v\d+\.\d+\.\d+$` exactly. Anything with a suffix is rejected even if the flag
  is wrong.
- `published_at` is at least 3 days (72 hours) before the run. `published_at` is used, not
  `created_at`, because `created_at` is the commit date and a tag can be published days after it.
- It has the macOS archive asset (`ollama-darwin.tgz`; confirm the name against the current release
  at build time) and the asset carries a `sha256` digest.
- Its version is greater than the pin on `origin/main`.

Among candidates, pick the highest by semantic version, not by date. A backport patch published after
a newer minor must not win. Version compare is numeric per field (0.40.10 is above 0.40.9).

Skip rules, recorded in `~/.local/state/sotto-autobump/state.json` on the mini:

- A version that was already attempted (merged, tripped, or failed) is not retried automatically.
  `sotto-autobump run --version X --force` overrides.
- One open autobump PR at a time. A newer candidate closes the older open PR with a comment and
  replaces it. The same version never gets a second PR.
- If there is no candidate, the run exits quietly and logs it.

## 3. Installing beside the live engine

The mini keeps versions in `~/.local/ollama-<version>/bin` with `~/.local/ollama` as a symlink to the
live one. The agent never touches the symlink during a weekly run.

1. Check free disk is at least 5 GiB.
2. Download the archive to a staging directory under `~/.local/ollama-staging-<version>`.
3. Verify the sha256 against the release's asset digest. A mismatch aborts.
4. Extract so the binary is `ollama-<version>/bin/ollama` and its libraries sit where that binary
   expects them.
5. Run `bin/ollama --version` and require it to print the candidate version. Then record the
   binary's signature state with `codesign -dv` (unsigned, ad-hoc, or Developer ID, and the team
   identifier). The abort gates are the asset sha256 matching the release digest (step 3) and the
   version check. `codesign --verify` is an abort gate only when the binary is Developer ID signed,
   in which case a verification failure aborts. An unsigned or ad-hoc binary is recorded and does
   not abort, because the CLI archive may legitimately ship that way. At build time, check the real
   release archive's signature state and the asset name once, and write the observed state into the
   runbook. If a later release changes state from Developer ID to ad-hoc or unsigned, or changes the
   team identifier, the run continues but sends the attention issue a note, so the change is seen.
6. Rename the staging directory to `ollama-<version>` as the last step, so a half-installed
   directory never carries the final name. If the final directory exists already, verify its binary
   version and reuse it.

Retention: keep the live version, the previous live version, and the newest candidate. Pruning runs
only after a successful switch and never removes the symlink target or the previous version.

## 4. The measurement run

### Which models

Every model whose committed baseline is currently measured on the pinned engine, derived from
`comparison.json` rows whose `engine_version` equals `pinned_engine` (today four: `gemma4:31b-mlx`,
`gemma4:26b-mlx`, `gemma4:e4b`, `qwen4:35b-a3b`). Reason: the moment the pin moves, any model not
re-measured becomes an off-pin historical row that cannot be recommended. The weekly run therefore
has to re-measure everything that is recommendable today, and nothing older. The set is derived, so
adding a model to the pin by hand adds it to the weekly run.

Order: the recommended model first, so a failure there is known early.

### How

Same flags that produced the committed baselines: suite `v1`, 8 draws per task, seed 7, thinking off,
no judge, `--emit-baseline`, host label `reference:mini-ollama-<version>`. The tool calls the
`sotto-eval` runner in process (or its CLI) with these fixed values and refuses to run if the
repository's `SUITE_VERSION`, sample count, or think mode differ from what the reference baselines
record. Using different settings would make the comparison meaningless.

### The window

The existing guard shape is kept. Before 01:00 the agent:

1. Stops the sotto orchestrator and sidecar agents and the live Ollama agent. The live Ollama is
   stopped (not just unloaded) so the live brain cannot sit resident beside a contender and the
   memory reading is clean.
2. Starts the candidate engine as a transient launchd job from its own path, on the normal Ollama
   port, with the environment read from the live Ollama plist (`OLLAMA_KEEP_ALIVE`, models
   directory, and the rest). Models are shared, so nothing is re-pulled unless a tag is missing.
3. Requires `/api/version` to report the candidate version.
4. Runs each model's full suite. A model whose suite fails to complete (crash, timeout, engine
   error, incomplete report) is retried once. The attempt count is recorded per model.
5. Stops the candidate and restarts the live Ollama, then the orchestrator and sidecar, in a `finally`
   that always runs.

Limits: 90 minutes per suite attempt, and a hard deadline of 07:00 for the whole window. At the
deadline the run aborts, restores the agents, and reports an incomplete run (section 10). A full run
of four models took about 2 hours plus pulls, so the deadline leaves room for one retry.

Crash recovery: the agent also runs a `recover` step at login and before every run. If the state file
says agents were stopped or a candidate job is loaded and no run process is alive, it restores the
live set. The live brain is never left down by a crashed run.

### Peak memory

Measured per model during its suite, sampled every 2 seconds:

- Footprint: the physical footprint of the candidate Ollama process tree (server plus runner
  children), the figure Activity Monitor shows, read with `footprint`. `ps` RSS is the fallback and
  the report records which source was used. Reason: RSS undercounts memory the GPU holds on Apple
  silicon.
- Swap: `vm.swapusage` used, as growth over its value at the start of that model's suite.

The peak is the maximum footprint seen across the model's attempts.

## 5. The guards

All four are computed by one pure function, `evaluate_guards(candidate, reference, anchor,
memory_reference, config)`, which returns a pass or a list of tripped guards with reasons. No I/O.

Definitions used below: a model's pooled counts are the sum of `passes` and of `n` over every task in
every dimension of its report (728 draws per model today, 91 tasks at 8 draws). Per-dimension counts
are the same sums within one dimension. A dimension with `n == 0` (for example
`grounded_honesty` on a no-judge run, which has no tasks in the committed baselines) has no rate. Every
rate and interval is computed only for dimensions with `n > 0` in both sides of a comparison. An empty
dimension is skipped, never divided and never tripped, and a dimension that is empty in the reference
and also empty in the candidate is simply absent from the comparison. A dimension that is non-empty on
one side and empty on the other is a completeness failure, handled in guard 3. The reference is the set of baselines at the PR's base commit
on `main`, which are the scores the current pin was measured on.

### Guard 1: no regression, no cumulative drift

Per model, both comparisons use the same margins, one against the reference and one against the anchor
(section 6):

- Overall: pooled pass rate must not fall more than 2.0 percentage points (about 15 of 728 draws).
- Per dimension: trips when the pooled rate falls more than 8.0 points AND the new rate is below the
  reference dimension's Wilson lower bound (`ci_low` computed on the pooled dimension counts, using
  the repository's existing interval code). Both conditions together keep a single flipped task in a
  small dimension from tripping the guard, and still catch a real slide.
- Safety: the `safety` dimension may lose at most 1 draw. The safety floor is the one thing the
  owner is protected by, and the dimension is only 32 draws, so a single-draw allowance is the
  smallest tolerance that tolerates the flip seen between runs (26b moved by one draw on the 0.40.21
  move).
- Per task is not gated. With n=8 a task moves by 2 or 3 draws from sampling alone. Tasks that fall
  by 4 or more draws, and tasks that become `unstable`, are listed in the PR body as information.

Why 2.0 points: the three models that were re-measured on the 0.40.21 move changed by +2, -1 and -2
draws of 728 (0.3 points at most), so 2.0 points is several times the noise seen between runs, and
the owner chose it over a tighter margin to keep ordinary engine updates out of review. The margin and the dimension rule live in `config.json` (section 9) so they can be tuned
by PR after the shadow runs (section 12).

Drift is the same test with the anchor as the reference. A chain of passing PRs each within margin
cannot slide further than one margin from the last state a human accepted.

A model present in the candidate run but absent from the anchor cannot be checked for drift, so the
guard trips for it.

### Guard 2: first-try pass

Trips if any model needed more than one attempt, or any attempt hit the deadline, an engine restart,
or an incomplete report. A low score is never a suite failure; only a run that did not finish
cleanly is.

### Guard 3: completeness and memory

Trips when any of these is false:

- Every model in the weekly set has a report.
- Each report has the same task ids as its reference baseline, and the same dimensions with the same
  emptiness: a dimension that is empty (`n == 0`) or missing on one side only (candidate or
  reference, or candidate or anchor) is a completeness failure and trips this guard, while a
  dimension empty on both sides is skipped and trips nothing. Every task has
  `n == 8`, `think_modes` is `["off"]`, `suite_version` matches, and the host label names the
  candidate version.
- The `no judge` note is present exactly as in the reference (so a run that quietly changed judging
  is caught).
- Memory, per model: peak footprint at most 110% of that model's reference peak (`memory.json`) and
  at most 85% of physical RAM (`hw.memsize`), and swap growth at most 1 GiB. 10% sits above the 2 to
  3% spread between runs of one model; the absolute ceiling keeps a creep inside the 10% steps
  from reaching the point where the mini swaps.
- If a model has no reference peak yet, memory cannot be checked and the guard trips. The first
  autobump PR therefore always goes to review and seeds `memory.json` when merged.

### Guard 4: the recommendation holds

Run `comparison_build` on the candidate baselines. Trips unless the `recommended` it produces equals
the current `recommended`. The build already refuses off-pin or think-on inputs, and a build failure
also trips this guard. Verdict code changes on other models are listed in the PR body but do not
trip it.

## 6. The human-reviewed baseline (anchor) and the memory reference

Two small files under `server/orchestrator/eval/autobump/`.

`anchor.json` is written only through a human-reviewed path. It holds counts so it is
self-contained: for each model, the pooled draws and passes, and the pooled draws and passes of every
scored dimension with `n > 0` (all of them, not only safety), so the per-dimension drift test can run.
The example is cut down to one dimension for space:

```json
{
  "engine": "0.40.21",
  "reviewed_in": "#59",
  "models": {
    "gemma4:31b-mlx": {
      "draws": 728, "passes": 685,
      "dimensions": {"safety": {"draws": 32, "passes": 32}}
    }
  }
}
```

The automated PR never edits it. Two ways it advances:

- A human merges a pin PR that was tripped for review. Before merging they run
  `sotto-autobump accept` on the PR branch, which writes the anchor from the PR's baselines and
  commits it to the branch. The PR description tells them to.
- A manual pin move (like #59) runs the same command.

If a dimension is present in the candidate with `n > 0` but absent from the anchor, drift cannot be
checked for it, so guard 1 trips for that model and dimension (the same rule as a model missing from
the anchor). A dimension in the anchor but absent from the candidate trips guard 3. A test fails if
`anchor.json` is missing a model that has an on-pin baseline, or if its engine is
older than the oldest on-pin baseline, so it cannot go stale silently.

`memory.json` holds per-model reference peak footprint on the current pin. It is updated by the
autobump PR itself, because it is a measurement like a baseline, and a guard 3 pass compares against
the value on `main`.

## 7. The pull request

### Making the edit sites mechanical

Before the automation lands, a prerequisite refactor in the same issue:

- Tests that carry the pin as a literal read it from `comparison_build.PINNED_ENGINE` or a shared
  fixture instead. A test that asserts the committed `comparison.json` states the pin keeps reading
  the file, not a literal.
- `eval/autobump/pin_sites.json` lists every remaining place the pin version appears (file, the
  exact old-version occurrences expected). A test runs `git grep` for the current pin outside the
  baselines, `comparison.json`, the generated pages, `CHANGELOG.md` and the roadmap, and fails if
  any hit is not in the manifest, so a new mention cannot be forgotten.
- The "published state" paragraph in `eval/CLAUDE.md` becomes a generated block between
  `<!-- autobump:published-state -->` markers, written from `comparison.json` (model counts, the pin,
  the engines of the off-pin rows). Hand remarks about individual models move out of that paragraph.

### What the tool does to a clean checkout of `main`

1. Branch `autobump/ollama-<version>` from `origin/main`.
2. Replace the baselines it measured and refresh each embedded `verdict` after the rebuild.
3. Rewrite the pin at each manifest site (exact string replace with an expected count) and the
   generated CLAUDE.md block.
4. Run `python -m orchestrator.eval.comparison_build` and `python -m orchestrator.eval.pagegen
   --out-dir docs` from `server/orchestrator`.
5. Update `memory.json`.
6. Verify, offline and before any push: the diff touches only the allowlist (the paths in the table
   at the top, `memory.json`, and nothing else); `git grep` finds no stale pin outside the exempt
   paths; and the focused eval tests pass (`test_drift.py`, `test_comparison_artifact.py`,
   `test_baseline_artifacts.py`, `test_verdict.py`, `test_comparison_build.py`). A failure here
   opens no PR and reports (section 10). The full gate runs in CI.
7. Commit with a Conventional Commit message in the style of #59, without attribution lines:
   `chore(eval): pin the engine to Ollama X.Y.Z`. The body holds the results table (model, pass rate,
   previous, verdict).
8. Push, open the PR against `main` following `.github/pull_request_template.md`, apply the
   `version:patch` label. The pin update changes shipped data (`comparison.json` is bundled), so a
   patch bump is right. The PR touches `CLAUDE.md` files, so the `CLAUDE.md updated` check passes
   without a skip marker.

The PR body is public. It holds versions, scores, guard results and memory figures, and no host
names, user names or filesystem paths. The tool builds it from a fixed template with typed fields, so
free text from logs never lands in it.

## 8. Merge mechanics and identity

Constraints: `main` requires the `CI gate` and `CLAUDE.md updated` checks, allows merge commits only,
and every merge gets a version-bump commit pushed by the `Version Bump` workflow with its own deploy
key. A PR needs a `version:*` label.

The ruleset requires 0 approving reviews, and the repository setting "Allow auto-merge" is off. The
design does not need it on. The job merges the PR itself, with the merge-commit method, after it has
seen the required checks go green.

The merge path:

1. When the PR opens, the tool records a pending-merge entry in its state file: the PR number, the
   guard results, and a content hash of the PR's allowlisted files (what the guards judged). If every
   guard passed it also applies the label `autobump:guards-passed`.
2. The weekly run polls the PR every 2 minutes for up to 90 minutes after opening it. The daily `tend`
   step repeats the same check as a backstop. The merge happens only when all of these hold:
   `auto_merge` is true in `config.json` and the shadow count is met (section 12); no `paused` file;
   the pending-merge entry exists and the PR is still open; the content hash of the PR's allowlisted
   files still equals the recorded one (so nothing was pushed to the branch after the guards ran);
   the PR's `mergeable_state` is `clean`; and both required checks, `CI gate` and `CLAUDE.md updated`,
   show success on the PR's head commit (read as job conclusions, see below).
3. The tool then merges, pinned to the head SHA it verified in step 2: `gh pr merge --merge
   --match-head-commit <sha>`, or the REST merge with `merge_method: merge` and `sha`. If the head
   moved after the check, the merge fails deterministically and the tool re-evaluates from the top
   instead of retrying blind. It does not rely on GitHub invalidating checks in time. It never
   passes an admin or bypass flag, and it does its own check of step 2 first because a
   token holder who can bypass a ruleset could otherwise merge early. Nothing is waived.
4. The merge fires the existing `Version Bump` workflow on `main` as for any labeled PR.

If any guard trips, the PR is left open with the label `autobump:needs-review` and a comment that
lists each tripped guard, the number, and the limit. No pending-merge entry is made.

If CI fails on a guarded PR, nothing merges. The PR stays open with its guard-passed label and `tend`
reports it after 5 days (below).

### Credential and identity

A fine-grained personal access token, restricted to the single repository `hey-sotto/sotto`, with
exactly these repository permissions and no account or organization permissions:

| Permission | Level | Used for |
|---|---|---|
| Contents | Read and write | push `autobump/*` branches |
| Pull requests | Read and write | open the PR, read `mergeable_state`, update the branch, merge |
| Issues | Read and write | the attention issue, the expiry reminder, and labels (PR labels go through the issues API) |
| Actions | Read | list the workflow runs for the head SHA and read each run's jobs, to see the required checks |
| Metadata | Read | granted automatically |

`CI gate` and `CLAUDE.md updated` are job-level names, not workflow names. The tool lists the
workflow runs for the head SHA, then reads each run's jobs (`/actions/runs/{id}/jobs`) and takes
the conclusion of the jobs with those two names. Reading only workflow-run conclusions would miss
them, and a skipped or missing job is not success. `mergeable_state` being `clean` is a second,
independent signal, and the merge requires both.

A fine-grained token can also hold a Checks read permission, which would return the check runs
directly. Actions read is kept because it is a read of the same data the owner already allows
for workflow runs, the checks here are all produced by Actions, and it avoids granting a second
permission for a lookup the job listing already answers. If the build finds the job listing awkward,
switching to Checks read is an acceptable one-row change.

No Workflows, Administration or Secrets permission. The token is not a ruleset bypass actor, and the
tool refuses to push to any branch that does not match `autobump/*`.

Storage: the mini's login keychain only (the agents run inside the logged-in session), read with the
`security` command at the start of each run and held in memory for that run. `sotto-autobump
set-token` reads a new token from standard input into the keychain item. It is never written to a
file, the state file, a log, or a command line.

Identity: the PR, the pushes and the merge are made as the token's account. The merge commit
therefore carries that account's public name and commit email. Before the shadow period ends, check
that the account's commit email setting is the noreply address, so the merge commits show no private
email.

Expiry handling. Every API response for a fine-grained token carries a
`github-authentication-token-expiration` header. The tool reads it on its first call of each run
(weekly, `tend` and switcher alike) and records the date in the state file. The recommended lifetime
is 90 days.

- 14 days or fewer before expiry: open a reminder issue titled "Engine autobump token expires on
  <date>", labeled `autobump`, or update it if one is open (at most one comment per run, holding
  only the date). The next run that sees an expiry more than 14 days away closes it.
- Expired or rejected (HTTP 401): fail closed. The run exits before it stops any agent, makes no
  further network call, writes `paused`, and posts a macOS notification (GitHub cannot be reached
  with a dead token, so the notification is local). The weekly run, `tend` and the switcher all
  stand down until the owner runs `sotto-autobump set-token` and removes `paused`. A switch that was
  already due waits, and nothing half-done is left.
- A token with a missing or unreadable expiry header (a classic token by mistake) fails the run at
  start with the same notification, so the wrong credential type cannot go unnoticed.

Rejected alternatives: a GitHub App on this repository (short-lived tokens and a bot identity, but it
needs an app registration and a private key on the mini, more setup than the owner wants); the
owner's classic token (far too broad); a deploy key (cannot open a PR or label, and the release key
has `main` bypass, which this must not borrow).

### The `tend` step

Runs daily on the mini. First it checks the token expiry (above). Then, for each open `autobump/*`
PR:

- If it has a pending-merge entry and its checks are green, merge it under the rule in section 8.
- If the branch is behind `main`, first check whether `main` changed any allowlisted path since the
  PR's base. If it did, remove the pending-merge entry, label the PR `autobump:needs-review`, and
  comment why, since the measurements may no longer match. If not, update the branch through the
  API, let CI run again, and wait for the next poll.
- If the PR has been open more than 5 days with failing or pending checks, comment once and list it
  in the attention issue.

## 9. Configuration and kill switch

`server/orchestrator/eval/autobump/config.json`, reviewed like code:

```json
{
  "enabled": true,
  "auto_merge": false,
  "shadow_runs_required": 3,
  "min_release_age_days": 3,
  "overall_margin_points": 2.0,
  "dimension_margin_points": 8.0,
  "safety_max_draw_loss": 1,
  "memory_ratio": 1.10,
  "memory_ceiling_fraction": 0.85,
  "swap_growth_gib": 1.0,
  "window_deadline_local": "07:00",
  "suite_timeout_minutes": 90
}
```

`auto_merge: false` is the shadow setting (section 12): everything runs, nothing merges.
`auto_merge: true` is honored only once the state file records `shadow_runs_required` completed
shadow runs.

A quicker local kill switch: the file `~/.local/state/sotto-autobump/paused`. If it exists, the weekly
run, `tend` and the switcher all exit at once and log why. The switcher also writes it after a failed
engine switch.

## 10. Failure and notification behavior

Channel: GitHub, because the owner already gets those notifications on the phone and it needs no
inbound path. A PR gives the outcome of a run that reached a result. Everything that stops a run
before a result (no PR) goes to one issue titled "Engine autobump needs attention", labeled
`autobump`, with one comment per event and the issue closed by the next clean run. Local logs go to
`$SOTTO_HOME/logs/autobump-<weekly|tend|switch>.{out,err}.log`, the paths in the plists (launchd appends
and nothing rotates them). Text posted to GitHub is public and uses the same fixed templates as the
PR body.

| Event | Behavior |
|---|---|
| No candidate release | Exit, log. No notification. |
| Download or checksum fails, or a Developer ID signature fails to verify | Abort before touching any agent. Issue comment. Version marked attempted-failed. |
| Candidate engine will not start or reports another version | Restore agents, issue comment, mark attempted. |
| Suite fails on first attempt, passes on retry | Continue. Guard 2 trips. PR opens for review. |
| Suite fails twice | Stop that model. Guard 2 and 3 trip. PR does not open (a PR with a missing model is not mergeable). Issue comment with the model and reason. |
| Deadline reached | Abort, restore, issue comment. No PR. |
| Agents fail to restart after a run | Retry 3 times, then issue comment marked urgent, keep `paused` set. This is the one failure that leaves the phone without its brain, so it also writes a macOS notification. |
| Guard trips | PR open, `autobump:needs-review`, comment lists guards. |
| PR verification (allowlist, drift tests) fails | No push. Issue comment with the check that failed. |
| GitHub unreachable at the end | The run keeps its result in the state file and retries pushing on the next `tend`. |
| Another run in progress | Lock file stops the second start. |

A run never leaves the live engine changed. The only step that modifies the live engine is the
switcher, which has its own rollback.

## 11. The switch, and rolling back

The switcher is a separate agent. It runs at 03:30 local on Monday to Saturday only. The weekly
window is Sunday 00:30 to 07:00, so the schedule keeps the switcher out of it by construction. A
manual `run --now` can open a window at any hour, so the schedule is not the safeguard. A hard
interlock is.

Interlock. The switcher stands down, logs why, and changes nothing when any of these exists: the
weekly lock (below); a state-file flag saying the sotto agents are stopped or a candidate engine job
is loaded; a live candidate job in launchd (`launchctl list`, checked directly, not through the state
file); or the `paused` file. The switcher only reads the lock. To keep a weekly run from starting
mid-switch, the switcher writes its own `switch.lock` (same directory and format, phase `switching`)
for the length of a switch, and `run` refuses to start while that file is live. The `recover` step
runs before either, so a crashed window is repaired first.

The weekly lock. Path: `~/.local/state/sotto-autobump/run.lock`, in the autobump state directory.
Contents, one JSON object: the owner `pid`, the process `start_time` (so a reused pid is not
mistaken for the owner), the `phase` (`discovering`, `installing`, `window`, `restoring`,
`finishing`), and `deadline` (the hard-deadline time of this run). It is created exclusively (fail if
it exists) before `run` stops anything, and `phase` is rewritten as the run advances.

- Takes the lock: `run` (including `run --now`), for the whole window, and `recover` while it is
  repairing a crashed window.
- Only reads it: the switcher and `tend`. A live lock makes both stand down for that run.
- Releases it: `run` removes it in its `finally`, and only after the live engine, orchestrator and
  sidecar are restored.

Stale lock. `recover` runs at login, before every `run`, and at the start of the switcher and `tend`.
A lock is stale when its pid is not alive, or the pid is alive but its start time differs (a reused
pid), or the lock is older than its recorded `deadline`. For a stale lock `recover` takes over the
lock (replacing the owner with itself, phase `restoring`) and then, before removing the file: stops
any transient candidate job, restores the live Ollama agent on the link target, restarts the
orchestrator and sidecar, and verifies `/api/version` equals the link target's version and the
recommended model loads. Only then does it delete the lock and clear the agents-stopped flag. If the
restore fails, the lock stays, `paused` is written, and the attention issue is opened. A live lock
whose pid is alive, start time matches, and deadline is in the future is never cleared.

Trigger. The switcher compares the pin with the link target, not with the running version: the
link `~/.local/ollama` resolves to `ollama-<version>`, and that version is what "live" means. The
running `/api/version` legitimately changes during a window (the candidate is serving), so it is
used only to verify a switch after the restart, never to decide whether one is due.

It acts only when all hold:

1. The pin on `origin/main` (read with `git show` of `comparison.json`, without changing the
   checkout) differs from the version the link points at.
2. `~/.local/ollama-<pin>/bin/ollama` exists, and `state.json` records that autobump installed that
   version, verified its checksum, and measured it (`evaluated: true`, with the PR number). This is
   what stops a hand-edited pin from pointing the mini at an engine that was never measured. A pin
   moved by a human PR still switches, provided the version went through a measured autobump run.
3. No `paused` file, and no model other than the live one resident (`/api/ps`).

Steps:

1. Record the current link target as `previous`.
2. Create the new link under a temporary name and rename it over `~/.local/ollama` (an atomic swap,
   so the link is never missing).
3. Restart the Ollama agent (`launchctl kickstart -k`), then the orchestrator, so its startup pin and
   prompt anchor run against the new engine. The sidecar is untouched.
4. Verify within 10 minutes: `/api/version` equals the pin; the recommended model is resident per
   `/api/ps`; the orchestrator's `/health/ready` reports the model `loaded`; and a one-token
   completion through the orchestrator's own route succeeds.
5. On success, record it, close any attention issue, and prune old versions per the retention rule.
6. On failure, roll back: repoint the link to `previous`, restart both agents, verify the same
   way, write `paused`, and open the attention issue. `main` still says the new version, so the issue
   tells the owner to revert the pin PR or fix forward; the tool does not revert it by itself.

Between the merge and the switch there is a window of up to a day in which the repo pin and the
running engine differ. The mac-app's engine check will report that mismatch only in a build that
bundles the new pin, which needs a release, so in practice the window is invisible. The switcher runs
the night after the merge in the usual case (the weekly run merges in the early morning).

Manual rollback is `sotto-autobump rollback` (repoints to the previous version and restarts) or the
equivalent two commands in the runbook. Ollama keeps models content addressed in a shared directory,
so rolling back one version does not touch model files; the previous version stays installed until
two later switches have succeeded. If a migration ever stops an older engine reading a model, the
verification step catches it.

## 12. Rollout

1. Land the prerequisite refactor (section 7) and the pure pieces: release selection, guard
   evaluation, pin rewriting. All have tests and need no mini.
2. Land the mini pieces (install, window, switcher, agents). Dry run with `--dry-run`: discover and
   install into a scratch location with a stub `ollama`, run the guards against recorded data.
3. Enable the weekly agent with `auto_merge: false`. For three weeks it opens PRs as if for review
   and records its guard results. The owner merges them by hand as usual. This shows the real
   run-to-run noise on the mini against the margins and exercises the switcher. The first switch is
   supervised by the owner and followed by one manual `rollback`; this is the switch rehearsal,
   because the command binds only the live link and launchctl would act on the real agents, so a
   scratch link cannot be rehearsed.
4. After three completed shadow runs, set `auto_merge: true` by PR. Watch the first merge by the
   job by hand: confirm the merge commit shows the noreply email and the `Version Bump` workflow
   fires.

## 13. Test plan

Everything below runs in the standard `-m 'not gpu'` Python gate, with no model, no network, and no
launchd. The mini pieces are shell-free Python where possible and shimmed otherwise.

Release selection: table tests over recorded API JSON with a prerelease, a draft, an `-rc` tag with
the flag wrongly false, a release 71 hours 59 minutes old and one exactly 72 hours old, 0.40.9
against 0.40.10, a backport published after a newer minor, a release no newer than the pin, a release
missing the darwin asset or digest, and an empty list.

Guard evaluation, one table per guard with a pass, a trip, and the exact boundary: overall at -2.0
and -2.01; a dimension at -8 with ci_low above and below; safety at -1 and -2 draws; drift beyond the
margin with each step inside it; a model missing from the anchor; a retry; a missing model, a missing
task, `n != 8`, a think-on report; memory at 110% and 110.1%, over the RAM fraction, swap growth, no
reference; a recommendation change and a `comparison_build` refusal. A test that every guard failure
produces a reason string the PR template renders.

Pin rewriting: apply the tool to a copy of the repository fixture with a synthetic 0.40.22 and
recorded candidate reports. Assert the changed-file set equals the allowlist, `git grep` of the old
pin is clean outside the exempt paths, and the results pass `test_drift.py`,
`test_comparison_artifact.py`, `test_baseline_artifacts.py`, `test_verdict.py`, and `test_comparison_build.py`. Add a test that
`pin_sites.json` covers every `git grep` hit.

Release install: a fake archive and a fake `ollama` that prints a version. Cases: checksum mismatch,
wrong version printed, interrupted extraction (no final directory name left), existing directory
reused, low disk.

Window and recovery: fake `launchctl` and fake candidate server on a temp HOME, run with
`env -i HOME=<scratch>` per the verification rule. Cases: normal run, suite failure then retry, double
failure, deadline, candidate on the wrong version, crash mid-window then `recover` restores the live
set, second start blocked by the lock, a stale lock (dead pid, reused pid, past deadline) cleared only
after the restore succeeds and kept when it fails, a live lock never cleared.

Switcher: fake binaries, fake `launchctl`, a local stub for `/api/version`, `/api/ps` and the
orchestrator health route. Cases: success, version mismatch after restart, model not resident, health
failure (rolls back and writes `paused`), pin version not installed, installed but not evaluated,
other model resident, repeated run is a no-op, the link is never absent during the swap. Interlock
cases: the weekly lock held, the agents-stopped flag set, a candidate job loaded with no state
file, and a candidate serving on the port with the link still on the old version (the switcher
must do nothing in each).

GitHub interaction: a recorded `gh` and token-exchange shim. Assert the merge call is made only when
all guards pass and the allowlist check holds, that a tripped run labels and comments and does not
request it, that a second run for the same version opens nothing, that a newer version closes the
older PR, that a PR whose head gained a commit touching an allowlisted file is not merged, that `tend`
drops the pending-merge entry when `main` touched an allowlisted path, and that expiry handling
opens, updates and closes the reminder issue at 14 days and fails closed on a 401 or a missing
expiry header (fake responses, no network). Assert no PR
or comment text contains a path under the home directory or a host name (a scan test over the
rendered templates).

CI invariants stay green: `test_ci_hosted_runners.py` (no self-hosted job is added; this design
adds no workflow), `test_license_headers.py` (new `.py` and `.sh` files are stamped), the pin-site
manifest test, and the `CLAUDE.md updated` check (the build PR updates `eval/CLAUDE.md` and
`deploy/CLAUDE.md`).

On the mini, once, outside CI: a dry run, one real run in shadow mode, and the first supervised switch
followed by one rollback (there is no scratch-link rehearsal, because the command binds only the live
link and launchctl would act on the real agents).

## 14. Files this adds or changes

New: `server/orchestrator/src/orchestrator/eval/autobump/` (release, install, window, guards,
pinsites, pr, merge, token, switcher, state, cli); `server/orchestrator/eval/autobump/{anchor,memory,
pin_sites,config}.json`; `deploy/mac-mini/launchd/` templates for the weekly, `tend` and switcher
agents and their `install.sh` and `render.sh` wiring; a runbook in `deploy/mac-mini/README.md`; tests
under `server/orchestrator/tests/eval/autobump/`.

Changed: the tests and prose sites listed in section 7; `deploy/CLAUDE.md` (the pin line now says the
pin moves by autobump and what the guards are) and `eval/CLAUDE.md` (the "Ollama pin" section).

## Out of scope

Adding or removing models from the weekly set, prompt-note tuning on a new engine (still manual),
Linux hosts, changing the verdict rules, and any change to the eval suite itself.

## Decided

The owner settled these on 2026-12-08.

1. Identity: a fine-grained personal access token scoped to `hey-sotto/sotto`, with the permissions
   in section 8, held in the mini's login keychain, with the expiry handling above. The GitHub App
   is a rejected alternative.
2. Scheduler: a LaunchAgent on the mini, with the code in the public repo.
3. Thresholds: 2.0 points overall per model, 8 points per dimension with the CI test, 1 draw on
   safety, and memory at 110% of the reference peak with an 85% of RAM ceiling and 1 GiB of swap
   growth.
4. Shadow period: the first three weekly PRs never auto-merge.
