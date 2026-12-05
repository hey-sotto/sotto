# Moving the autonomous engine to the Mac mini

The Mac mini is the right permanent home for the engine: it is always on, it does
not sleep on a closed lid, and it is the actual sotto server. This is a one-time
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
gh auth status       # must show push + PR + issue write to hey-sotto/sotto
claude               # log in once interactively (subscription), then exit
```

- For subscription auth, that one interactive `claude` login is enough; the runner
  reuses it.
- To run ungated on an API key instead, put `ANTHROPIC_API_KEY` in the launchd
  plist `EnvironmentVariables` (step 5), and you can skip the interactive login.

## 3. Clone and sanity-check

```bash
mkdir -p ~/projects && cd ~/projects
git clone git@github.com:hey-sotto/sotto.git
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
sed -i '' "s#/Users/USERNAME#$HOME#g" ~/Library/LaunchAgents/com.sotto.engine.plist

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
gh pr list --repo hey-sotto/sotto            # a new PR into milestone/phase-N
gh issue list --repo hey-sotto/sotto --search 'Decision Log in:title'   # Decision Log entries
tail -n 60 ~/projects/sotto/automation/.engine-logs/run-*.log
```

If the run shipped an issue end to end, the move is done. The kill switch and
`STATE.json` work exactly as before (they live in the repo), so pause/resume and
phase advancement are unchanged.

## Notes

- The mini will also become the inference host (Ollama, Parakeet, Kokoro) for sotto
  itself. Running the engine there is a stopgap that happens to share the box; keep
  an eye on resource contention once the models are loaded, and consider lowering
  the engine cadence (`StartInterval`) if needed.
- Everything else (playbook, selector, self-heal recovery) is identical; only the
  host changed.

## Personal environment (match your laptop)

The engine only strictly needs `claude`, `gh`, `uv`, `python3`, `jq`, and `git`
(step 1). This section is for getting the mini to your full daily setup.

### Fastest and exact: replicate the laptop with a Brewfile

This captures everything you actually have (formulae, casks, and Mac App Store
apps) instead of guessing names. On the **laptop**:

```bash
brew install mas                                   # so the dump includes App Store apps
brew bundle dump --describe --force --file=~/Brewfile
```

Copy `~/Brewfile` to the **mini** (AirDrop, scp, or a gist), then:

```bash
brew bundle install --file=~/Brewfile
```

One command installs the same formulae, casks, and App Store apps you run here.
Sign in to iCloud first so `mas` can fetch App Store items (Apple Music lives in
the built-in Music.app, so it comes with macOS; just sign in).

### Or, a curated starter set

If you would rather hand-pick rather than mirror everything:

```bash
# GUI apps (casks)
brew install --cask \
  orbstack \      # containers + Docker engine; the sotto compose stack uses this
  wave \           # Wave terminal
  zen \            # Zen browser
  obsidian \       # notes
  ente-auth        # Ente authenticator (use 'ente' as well for Ente Photos)

# CLI / dev tools (formulae): core plus the engine's deps
brew install git gh uv jq ripgrep fzf
```

Then the Claude Code CLI per its current install method, and `gh auth login` +
`claude` login as in step 2.

Notes:
- Apple Music: built into macOS as Music.app, no install, just sign in.
- Cask names occasionally differ from the app's display name. If one does not
  resolve, find it with `brew search <name>`.
- OrbStack is worth installing regardless: it provides the Docker engine the sotto
  `docker compose` stacks (`server/docker-compose.yml`, `deploy/`) expect.
- The Brewfile approach above is the reliable way to get parity; this list is just
  the SOTTO-relevant must-haves plus the apps you named.
