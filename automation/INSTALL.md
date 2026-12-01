# Running the SOTTO engine locally (unattended)

This drives the autonomous engine from your own machine instead of a cloud
routine. Your local `gh` does all the GitHub writes, so there is no cloud-auth
question. It is gated by whatever credential `claude` uses: your subscription
(subject to usage limits, but it auto-resumes on the next run) or an
`ANTHROPIC_API_KEY` (billed pay-as-you-go, not subject to subscription limits).

## What runs

- `run_engine.sh` launches headless Claude with `engine-prompt.txt` for ONE issue,
  then exits. It checks the kill switch first and no-ops while paused.
- `launchd/com.sotto.engine.plist` fires `run_engine.sh` every 2 hours.

## Prerequisites

- `claude` (Claude Code CLI) authenticated. To run ungated on an API key instead of
  your subscription, put `export ANTHROPIC_API_KEY=...` where the job can see it
  (or add it to the plist `EnvironmentVariables`).
- `gh` authenticated with push, PR, and issue write access to `hey-sotto/sotto`.
- `uv` and `python3` on PATH.

## The one switch only you can flip

`run_engine.sh` calls `claude --dangerously-skip-permissions` so the run never
blocks on an approval prompt. That is required for unattended operation and it is
deliberately your decision to enable, an agent cannot grant itself that. The engine
stays safe through the behavioral guardrails in `playbook.md` (never push or merge
to `main`, stop on the always-stop list). Run it only against this repo.

## Install

```bash
# from the repo root
chmod +x automation/run_engine.sh

# smoke-test by hand first (one issue, foreground):
./automation/run_engine.sh ; tail -n 40 automation/.engine-logs/run-*.log

# then schedule every 2h:
cp automation/launchd/com.sotto.engine.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.sotto.engine.plist

# run once on demand:
launchctl kickstart -k gui/$(id -u)/com.sotto.engine
```

Edit the absolute paths in the plist if your repo is not at
`/Users/<you>/projects/sotto`.

## Go live / pause

The engine ships paused. To let it work, set `paused: false` (and the right
`active_milestone`) in `automation/STATE.json` and commit it. To stop, set
`paused: true`, or unload the job:

```bash
launchctl bootout gui/$(id -u)/com.sotto.engine
```

## Watch it

```bash
tail -f automation/.engine-logs/run-*.log     # the latest engine run
gh pr list --repo hey-sotto/sotto             # PRs it opens into milestone/phase-N
gh issue list --repo hey-sotto/sotto --search 'Decision Log in:title'   # the log it appends to
```
