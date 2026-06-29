# Moving the autonomous engine to the Mac mini

The Mac mini is the right permanent home for the engine: it is always on, it does
not sleep on a closed lid, and it is the actual SOTTO server. This is a one-time
move. When it is done, the laptop plus `caffeinate` dance goes away.

Do these in order on the Mac mini.

## 1. Toolchain

```bash
# Homebrew (Apple Silicon installs to /opt/homebrew)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
brew install gh jq uv git
# Claude Code CLI (per the current install method on the mini)
#   e.g. the official installer; confirm `which claude` after.
```

Confirm everything resolves:

```bash
for b in claude gh jq uv git python3; do printf '%s -> ' "$b"; which "$b" || echo MISSING; done
```

## 2. Authenticate

```bash
gh auth login        # choose GitHub.com, SSH or HTTPS, grant repo + workflow scope
gh auth status       # must show push + PR + issue write to doyled-it/sotto
claude               # log in once interactively (subscription), then exit
```

- For subscription auth, that one interactive `claude` login is enough; the runner
  reuses it.
- To run ungated on an API key instead, put `ANTHROPIC_API_KEY` in the launchd
  plist `EnvironmentVariables` (step 5), and you can skip the interactive login.

## 3. Clone and sanity-check

```bash
mkdir -p ~/projects && cd ~/projects
git clone git@github.com:doyled-it/sotto.git
cd sotto
chmod +x automation/run_engine.sh
python3 automation/next_issue.py            # should print the next ready issue
( cd server/orchestrator && uv sync --extra dev && uv run pytest -q )   # gate is green
```

## 4. Never sleep

The Mac mini does not have a lid, but make sure it never sleeps while on power:

```bash
sudo pmset -c sleep 0        # never system-sleep on AC
sudo pmset -c disksleep 0
pmset -g | grep -E 'sleep|disksleep'   # verify
```

Enable automatic login (System Settings > Users & Groups > Automatic login) so the
user GUI session is always active. LaunchAgents only run inside a logged-in user
session; auto-login keeps the engine firing across reboots without a human.

## 5. Install the launchd job

The committed plist hardcodes the laptop's paths. Copy it, then fix the paths for
the mini (home dir, repo path, and the Homebrew PATH).

```bash
cp automation/launchd/com.sotto.engine.plist ~/Library/LaunchAgents/

# rewrite the laptop paths to this machine's (edit USER if different)
sed -i '' "s#/Users/<you>#$HOME#g" ~/Library/LaunchAgents/com.sotto.engine.plist

# load it
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.sotto.engine.plist

# smoke-test one run now and watch it
launchctl kickstart -k gui/$(id -u)/com.sotto.engine
tail -f ~/projects/sotto/automation/.engine-logs/run-*.log
```

Confirm `EnvironmentVariables > PATH` in the plist includes `/opt/homebrew/bin`
(Apple Silicon). Add `ANTHROPIC_API_KEY` there if you chose API-key auth.

## 6. Decommission the laptop runner (important)

Run the engine on exactly ONE machine. Two runners can race to claim the same
issue (the `status:in-progress` label is the lock, but there is a small window).
On the laptop:

```bash
launchctl bootout gui/$(id -u)/com.sotto.engine    # stop the scheduled job
rm ~/Library/LaunchAgents/com.sotto.engine.plist
# and stop the caffeinate terminal / undo pmset:
#   Ctrl-C the caffeinate, or: sudo pmset -c sleep 1
```

## 7. Verify the handoff

On the mini, after the smoke-test run:

```bash
gh pr list --repo doyled-it/sotto            # a new PR into milestone/phase-N
gh issue view 98 --repo doyled-it/sotto      # Decision Log entries
tail -n 60 ~/projects/sotto/automation/.engine-logs/run-*.log
```

If the run shipped an issue end to end, the move is done. The kill switch and
`STATE.json` work exactly as before (they live in the repo), so pause/resume and
phase advancement are unchanged.

## Notes

- The mini will also become the inference host (Ollama, Parakeet, Kokoro) for SOTTO
  itself. Running the engine there is a stopgap that happens to share the box; keep
  an eye on resource contention once the models are loaded, and consider lowering
  the engine cadence (`StartInterval`) if needed.
- Everything else (playbook, selector, self-heal recovery) is identical; only the
  host changed.
