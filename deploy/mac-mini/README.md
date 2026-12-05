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

## Acceptance checklist (issue #148)

- [x] Auto-start + restart on crash via committed, documented launchd agents (`install.sh`, `launchd/`).
- [x] Default-deny inbound firewall, loopback + one iroh UDP port (`firewall.sh`).
- [x] Encrypted backup + documented, tested restore of the key, trust store, and store (`backup.sh`, `restore.sh`).
- [x] This ops guide.
- [ ] **Operator:** `pmset` power settings + auto-login applied on the actual mini (step 2).
- [ ] **Operator:** a real backup destination mounted and the first restore tested (step 5).
