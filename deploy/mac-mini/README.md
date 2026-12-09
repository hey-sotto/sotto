# Operating the Mac mini as a durable sotto server

The Mac mini is the brain. This kit makes it stay up, survive reboots and crashes,
and be restorable (issue #148). It is **not** a web reverse proxy or ingress: sotto
uses iroh, so the mini exposes no inbound HTTP, only (optionally) one UDP port.

Two halves, as the issue frames it. The **plists, firewall, and backup scripts are
code** (here); the **power settings and backup destination are operator steps** (a
human with physical access does them). Both are below, in order.

## What's in here

| File | Role |
| --- | --- |
| `sotto-mini.env.example` | Copy to `sotto-mini.env` (git-ignored) and fill in paths, ports, and the backup destination. Everything else reads from it. |
| `launchd/*.plist.template` | LaunchAgents for the orchestrator, the iroh sidecar (listen mode), and Ollama. Rendered by `install.sh`. |
| `launchd/autobump-*.plist.template` | Weekly engine pin bump: the weekly, `tend` and switch agents, opt-in with `SOTTO_AUTOBUMP=1`. See section 6. |
| `install.sh` | Renders and loads the agents (auto-start on login, restart on crash). |
| `firewall.sh` | pf rules: default-deny inbound, allow loopback plus the one iroh UDP port. |
| `backup.sh` / `restore.sh` | Encrypted backup and tested restore of the iroh key, trust store, and canonical store. |

> **Why LaunchAgents, not LaunchDaemons.** Ollama needs the Metal GPU, which is
> only available inside a logged-in GUI session. A headless daemon (no session)
> cannot use Metal. So the services run as *agents* in the operator's session, and
> the mini must **auto-login** (an operator step below) so that session exists at
> boot.

## 1. Prerequisites

- The three binaries installed and their paths set in `sotto-mini.env`:
  `sotto-orchestrator`, `sotto-sidecar`, and `ollama` (Homebrew on Apple Silicon).
- `age` for the backups: `brew install age`.
- The model pulled (`ollama pull <tag>`). Pick the model in either app; `SOTTO_MODEL` is optional.

```bash
cp sotto-mini.env.example sotto-mini.env
$EDITOR sotto-mini.env      # paths, ports, backup dir + age recipient
```

## 2. Operator step: power (never sleep, restart after a power cut)

Physical/account settings a human sets once. On the mini, as an admin:

```bash
# Never sleep on AC; keep the disk spun up; wake/restart automatically after a
# power failure so the brain comes back without someone at the keyboard.
sudo pmset -c sleep 0 disksleep 0 displaysleep 10 autorestart 1 powernap 0
```

Then enable **automatic login** (System Settings -> Users & Groups -> Automatically
log in as ...) so the GUI session that Ollama's GPU needs is present at boot. This
is the one place the durable-server design trades a little at-rest security for
headless recovery; pair it with FileVault and a locked screen.

## 3. Install the services

```bash
./install.sh          # run as the SOTTO_USER, not root
```

This renders the plists into `~/Library/LaunchAgents`, loads them with `launchctl
bootstrap`, and creates `SOTTO_HOME/{logs,run,config,secrets,sidecar}`. It is
idempotent, re-run it after editing `sotto-mini.env` or a template. Check them:

```bash
launchctl print gui/$(id -u)/com.doyled-it.sotto.orchestrator
tail -f "$SOTTO_HOME/logs/"*.log
```

`KeepAlive` restarts a crashed service; `RunAtLoad` starts them at login. launchd
does not order agents, so the orchestrator may start before Ollama or the sidecar,
its own readiness retries (and `KeepAlive`) close that gap.

## 4. Firewall

```bash
sudo ./firewall.sh
```

Default-denies inbound, permits loopback and, when `SOTTO_IROH_BIND_PORT` is a fixed
port (the directly-reachable posture, transport.md 6.4), that one UDP port. With the
default ephemeral port (`0`) it opens nothing inbound, which is correct for the
relay / outbound-only posture. Review with `sudo pfctl -a com.doyled-it.sotto -sr`.

## 5. Backup and restore (mandatory)

Losing the iroh identity key re-pairs every device, so this is not optional. Set
`SOTTO_BACKUP_DIR` (an external or synced volume, not the boot disk) and
`SOTTO_BACKUP_AGE_RECIPIENT` (an age public key whose **private half you keep off the
mini**). Then:

```bash
./backup.sh           # writes SOTTO_BACKUP_DIR/sotto-backup-<ts>.tar.age
```

Schedule it (a `launchd` `StartCalendarInterval` agent, or cron). It encrypts
`node.key`, `trust.json`, and the store to the recipient, so a stolen backup reveals
nothing.

**Test the restore on a different Mac before you rely on it:**

```bash
./restore.sh sotto-backup-<ts>.tar.age /path/to/age-identity.key ~/sotto-restore-test
```

A restore that puts `node.key` and `trust.json` back means paired devices keep
working with no re-pairing. A backup you have never restored is not a backup.

## 6. Engine autobump (weekly Ollama pin bump)

Once a week the mini finds the newest stable Ollama release, installs it beside the live
engine, measures each recommendable model on it, and opens a pull request that moves the
engine pin. The pull request merges by itself only when every guard passes. The design is
in `docs/superpowers/specs/2026-12-08-engine-autobump-design.md`. The command is
`sotto-autobump`, built from `server/orchestrator/src/orchestrator/eval/autobump/`.

The autobump agents are opt-in. `install.sh` loads them only when `SOTTO_AUTOBUMP=1`, and
it removes them when that is not set.

### 6.1 What runs

| Agent (label suffix) | When | Command | What it does |
| --- | --- | --- | --- |
| `autobump-weekly` | Sunday 00:30 | `sotto-autobump run` | Discovers the release, installs and verifies it, stops the sotto agents and the live Ollama, measures every model on the candidate engine, restores the live set, evaluates the guards, and opens the PR. The window ends by 07:00 at the latest, and each suite attempt gets 90 minutes. |
| `autobump-tend` | Daily, 09:00 | `sotto-autobump tend` | Checks the token expiry. Merges a guarded PR once its required checks are green (only when `auto_merge` is true). Keeps open PRs current with `main`, and reports a PR that has sat with failing checks for 5 days. |
| `autobump-switch` | Monday to Saturday, 03:30 | `sotto-autobump switch` | Moves the live engine link to the pin on `origin/main`, but only when that version was installed and measured by autobump. Verifies the switch and rolls back on failure. |

The switch agent depends on the clone: it fetches `origin/main` there to read the pin, and
it creates the clone from `SOTTO_REPO` when the clone is missing.

The schedule keeps the switch out of the Sunday window. A manual `run --now` can open a
window at any hour, so the switch also checks a lock that the window holds. The lock is
the real safeguard. It lives at `~/.local/state/sotto-autobump/run.lock`.

Logs: each agent writes to `$SOTTO_HOME/logs/autobump-<weekly|tend|switch>.out.log` and
`$SOTTO_HOME/logs/autobump-<weekly|tend|switch>.err.log`. The command logs to stderr, so read
the `.err.log` first. launchd appends to these files and nothing rotates them.

### 6.2 The dedicated clone and disk use

The command keeps its own clone under the state directory, `~/.local/state/sotto-autobump/clone`.
Every run fetches it and resets it to `origin/main`, so it never keeps local edits. The
clone is created on the first weekly or switch run from `SOTTO_REPO` (the tend agent only reads an
existing clone, so it needs no `SOTTO_REPO`). The run reads `config.json` from the
clone once it exists, so a config change (including the kill switch) takes effect after the
next fetch.

Disk: the install step refuses to start below 5 GiB free. Each installed engine version takes
its own copy of the binary and libraries, and the run keeps the live version, the previous one,
and the newest candidate. The code caps one download at 2 GiB and the extracted tree at 6 GiB,
so a first estimate is up to three versions at 6 GiB each, plus the staging download while it
installs.

- Clone and build output size: `____` (not measured yet). Measure once after the first run
  with `du -sh ~/.local/state/sotto-autobump`, and record the figure here.

### 6.3 Install the command

1. Check `git --version` on the mini. The command needs git 2.31 or newer and fails at the
   push on an older one. The Xcode command line git is often older, so install a newer git
   if the check fails. git 2.50.1 was checked on the mini and passes.
2. Install the command from a checkout of the repository. The package declares the
   `sotto-autobump` script, so `uv tool install` puts it in `~/.local/bin`. Confirm with
   `sotto-autobump --help` (it exits 0). The exact install command is not yet verified on the mini.
3. Put `uv` in `~/.local/bin`, `/opt/homebrew/bin` or `/usr/local/bin`. The command looks for
   `uv` at those absolute paths, because launchd agents run with a PATH that lacks them.
4. In `sotto-mini.env`, set:
   - `SOTTO_AUTOBUMP=1`
   - `AUTOBUMP_BIN`, the absolute path from `command -v sotto-autobump`
   - `SOTTO_REPO`, the clone's source remote

   The command finds the orchestrator port and the sidecar socket itself, from the live orchestrator
   agent plist (`~/Library/LaunchAgents/com.doyled-it.sotto.orchestrator.plist`, keys
   `SOTTO_ORCH_PORT` and `SOTTO_SIDECAR_SOCKET` under `EnvironmentVariables`). The sotto Mac app
   layout (socket under `<SOTTO data dir>/sidecar.sock`, no port key, so port 8000) and the
   `install.sh` layout (`run/iroh.sock`, `SOTTO_ORCH_PORT`) both work. When the file is missing,
   malformed or lacks a key, the command falls back to the process environment, then to port 8000
   and `<SOTTO data dir>/run/iroh.sock`, and logs a warning for a malformed file. Nothing needs
   setting in `sotto-mini.env` for the probe.

   `OLLAMA_BIN` is not an autobump setting. The command does not read it. It matters here only
   because the live Ollama agent must run the engine link (`~/.local/ollama/bin/ollama`), not a
   versioned or Homebrew path.
5. Run `./install.sh` again. On a Mac whose services the sotto Mac app manages, run
   `./install.sh --autobump-only` instead, and never plain `./install.sh`. The plain run
   re-renders and reloads every template, which replaces the app's orchestrator, sidecar and Ollama
   agents with the templates here. `--autobump-only` renders and loads only the three
   `com.doyled-it.sotto.autobump-*` agents, needs `SOTTO_AUTOBUMP=1`, `AUTOBUMP_BIN` and `SOTTO_REPO`,
   and touches no other agent.
6. The live Ollama agent must exist at `~/Library/LaunchAgents/com.doyled-it.sotto.ollama.plist`.
   Without it, a run exits 1 early. While an autobump lock (`run.lock` or `switch.lock` in
   `~/.local/state/sotto-autobump`) is held by a live process inside its deadline, the sotto app
   stands back from the Ollama agent: it neither restarts it nor rewrites its plist, even with
   "manage model engine" on. A stale or malformed lock does not hold it.

Exit codes for every subcommand: 0 for success and for quiet stand-downs (disabled, paused,
a held lock, no candidate, a switch that is not due); 1 for any failure, including a rolled
back switch, a run that stopped before opening a PR, and a manual rollback that changed
nothing; 2 for bad usage (for example `--force` without `--version`).

### 6.4 The GitHub token

`sotto-autobump` authenticates with a fine-grained personal access token. It stays in the
mini's login keychain and is read at the start of each run. It never goes into a file, a
log, an argument, or the state file.

Create the token on the account that will author the PRs, pushes and merges. Restrict it to
the single repository `hey-sotto/sotto`, and grant exactly these repository permissions with
no account or organization permissions:

| Permission | Level | Used for |
| --- | --- | --- |
| Contents | Read and write | Push `autobump/*` branches |
| Pull requests | Read and write | Open the PR, read `mergeable_state`, update the branch, merge |
| Issues | Read and write | The attention issue, the expiry reminder, and labels |
| Actions | Read | List the workflow runs for the head SHA and read each run's jobs, to see the required checks |
| Metadata | Read | Granted automatically |

The token lifetime is 90 days. The first call of each run reads the expiry header and records
the date in the state file. Fourteen days before expiry the command opens (or updates) an
issue titled "Engine autobump token expires on <date>". A 401 response, or a response with no
expiry header (a classic token by mistake), fails closed: the run writes `paused`, posts a
local macOS notice, and stands down until you set a new token and clear `paused`.

Set the token from standard input only. Copy the token to the clipboard, then run:

```bash
pbpaste | sotto-autobump set-token
pbcopy </dev/null     # clear the clipboard
```

`set-token` reads the keychain item back and fails if the stored value differs from what it
sent, so a stored value that does not match is caught at once.

One-time smoke test of the keychain stdin path. The tests never ran `security`, so this is
the first real check that its prompt reads the piped value:

- [ ] `pbpaste | sotto-autobump set-token` exits 0 on the mini. Date: `____`. Result: `____`
- [ ] `sotto-autobump tend` makes its first authenticated call, exits 0, and leaves no new
  `paused` file. Expiry date recorded: `____`

If `set-token` exits 1 with a token error, the stored value is missing or wrong. Do not test
by putting the token on a command line.

### 6.5 The `paused` file

The kill switch is `~/.local/state/sotto-autobump/paused`. While it exists, the weekly run,
`tend` and the switch all exit at once and log why. The file holds one reason code. These are
all the codes, and what each one means:

- `token_failure`: a 401, an expired token, a missing expiry header, or an unreadable keychain
  item. Set the token (6.4) before clearing.
- `manual`: a manual `sotto-autobump rollback`. The switch would otherwise move the link forward
  again.
- `restore_failed`: `recover` could not restore the live set. The orchestrator and sidecar may be
  down, so the phone has no brain. The run lock stays in place.
- `restart_failed`: the agents would not restart after a measurement window. The run lock stays
  in place, in phase `restoring`.
- `switch_failed`: a switch did not verify, and the switch rolled back or could not settle.
- `rollback_failed`: a rollback did not verify.
- `settings_mismatch`: the weekly run's suite settings differ from the reference baselines. Nothing
  was stopped. Fix the settings or the baselines first.
- `state_corrupt`: `state.json` cannot be read. Nothing was stopped. Check that the file parses as
  JSON. It holds the shadow count and any pending merge, so do not delete it to clear the pause.

To clear it:

1. Read the reason: `cat ~/.local/state/sotto-autobump/paused`.
2. Fix the cause.
3. If the reason is `restore_failed` or `restart_failed`, or `run.lock` exists in
   `~/.local/state/sotto-autobump/`, run `sotto-autobump recover` first. Check that the
   orchestrator answers on port 8000 and that `/api/version` on port 11434 reports the link's
   version. Do not clear `paused` before this, because the next run would start on a broken set.
4. For `token_failure`, set the token first (6.4).
5. Delete the file: `rm ~/.local/state/sotto-autobump/paused`.

After a manual rollback, clearing the file lets the switch move the link forward to the pin on
`main` again, so decide what the pin should be before you clear it.

### 6.6 Record the real release once, before enabling

The release archive's name and signature state were never checked against a real release.
Record them from the actual release, before the weekly agent runs, and fill in the blanks:

<!-- pin-scan: off -->
- [x] Release checked (tag): `v0.40.21`. Date: `2026-12-09`
- [x] Archive asset name: `ollama-darwin.tgz`, as the spec expects.
- [x] The release API gives the asset a `sha256` digest: yes.
- [x] `codesign -dv` on the extracted `bin/ollama`. Signature state: Developer ID. Team
  identifier: `3MU9H2V9Y9`
- [x] `bin/ollama --version` prints the release version: `0.40.21`
<!-- pin-scan: on -->

A later release that changes the signature state or the team identifier does not abort the
run, but it sends a note to the attention issue. Record any change here.

### 6.7 Memory sampling: footprint and pgrep

The measurement window samples the candidate's memory with `footprint` and finds the
candidate's processes (the server and its runner children) with `pgrep -f`. The pattern is
anchored to the candidate binary path, and the command excludes its own pid. Check both on
the mini during the first shadow run:

- [ ] `footprint <pid>` on the candidate server. Trimmed sample (the header and the total
  line) pasted here: `____`
- [ ] `pgrep -fl '^<candidate binary path>( |$)'` lists the candidate server and its runner
  children and nothing else. Result: `____`

The pattern has not been checked against a real process list. If `pgrep` finds the wrong
set of processes, the memory figures are wrong. Do not count a shadow run until this check
passes.

### 6.8 Commit identity

The pull request, the pushes and the merge are made as the token's account. The merge commit
carries that account's public name and commit email. Local commits from the command use the
`autobump` noreply identity.

Before the shadow period ends, check the token account's GitHub email settings: "Keep my
email addresses private" is on, and the commit email is the `users.noreply.github.com`
address. Checked on `____`, result `____`.

### 6.9 Manual commands

- `sotto-autobump run --dry-run`: uses a stub engine and recorded reports. It makes no agent
  change, no GitHub call and takes no lock. Run this first.
- `sotto-autobump run --now`: the same as `run`. It opens a window at once. The window stops
  the orchestrator and sidecar, so the phone has no brain while it runs. Run it only when the
  phone is not in use.
- `sotto-autobump run --version X --force`: retries a version that was already attempted. Both
  flags are required.
- `sotto-autobump recover`: repairs a window that crashed mid-run and restores the live set.
  It runs at login and before every run, so run it by hand only after a crash. Then confirm
  the orchestrator answers.
- `sotto-autobump accept [--version X]`: run with exactly one open autobump PR (or name the
  version with `--version`). It checks the branch out in its own worktree, so the current
  directory does not matter. It writes `anchor.json` from the PR's baselines, commits it to the
  branch, and pushes. A tripped PR needs this before a human merges it.
- `sotto-autobump rollback`: repoints `~/.local/ollama` to the previous version, restarts
  Ollama and the orchestrator, verifies both, and writes `paused` (`manual`). It does not
  change `main`, so the pin still names the new version. Revert the pin PR or fix forward.
- `sotto-autobump switch`: runs on the schedule. Run it by hand only when no lock or
  `paused` file is in the way.

### 6.10 The first switch is the rehearsal

There is no isolated rehearsal. The command binds the live link (`~/.local/ollama`), and launchctl
acts on the real agents in the owner's GUI session. A scratch `HOME` would not help: it moves the
link and state, but it still stops and restarts the real orchestrator and Ollama agents, and it
lacks the keychain item.

So the first switch that actually moves the pin is the rehearsal, and it runs under your
supervision, on a quiet hour when the phone is not in use:

1. Confirm the pin on `origin/main` is installed and measured. Check that `~/.local/ollama-<pin>/bin/ollama`
   exists and that `state.json` records it as evaluated.
2. Confirm no lock or pause is in the way: `ls ~/.local/state/sotto-autobump/` should show no
   `run.lock`, `switch.lock` or `paused`.
3. Run `sotto-autobump switch` by hand. Exit 0 means it switched and verified. Exit 0 with a
   no-op reason means nothing was due. Exit 1 means it rolled back or failed.
4. Watch these while it runs and after it finishes:
   - `curl -s http://127.0.0.1:11434/api/version` reports the pin.
   - `curl -s http://127.0.0.1:8000/health/ready` reports the recommended model `loaded`.
   - `ls -l ~/.local/ollama` points at `ollama-<pin>`.
   - The `.err.log` for the switch agent has no error lines.
5. Then run `sotto-autobump rollback` once, to prove the way back. It exits 0 when it moved the
   link and verified it. Repeat the same four checks, pointing at the previous version.
6. `rollback` writes `paused` (`manual`). Clear it (6.5) only after you decide which version
   the mini should run. Then run `sotto-autobump switch` again to get back to the pin.

Record the result: date `____`, switch exit code `____`, rollback exit code `____`, anything
unexpected `____`.

### 6.11 Shadow period (owner only, not enabled by this repository)

Nothing in this repository turns autobump on. These are the owner's steps (spec section 12):

1. Keep `auto_merge` false in `server/orchestrator/eval/autobump/config.json`, set
   `SOTTO_AUTOBUMP=1` in `sotto-mini.env`, and run `./install.sh` to load the weekly agent.
2. For three weeks the weekly run opens PRs for review. Review each one, run `accept`, and
   merge it by hand as usual. Each completed run counts toward the shadow count in the state
   file.
3. After three completed shadow runs, open a PR that sets `auto_merge` to true. The setting
   is honored only once the state file records the completed shadow runs.
4. Watch the first merge by hand. Confirm the merge commit shows the noreply email, and that
   the `Version Bump` workflow fires.

## Acceptance checklist (issue #148)

- [x] Auto-start + restart on crash via committed, documented launchd agents (`install.sh`, `launchd/`).
- [x] Default-deny inbound firewall, loopback + one iroh UDP port (`firewall.sh`).
- [x] Encrypted backup + documented, tested restore of the key, trust store, and store (`backup.sh`, `restore.sh`).
- [x] This ops guide.
- [ ] **Operator:** `pmset` power settings + auto-login applied on the actual mini (step 2).
- [ ] **Operator:** a real backup destination mounted and the first restore tested (step 5).
