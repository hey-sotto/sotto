# Production readiness without big models

Date: 2026-11-25. Status: approved by the owner on 2026-11-25.

## Why

The owner wants Sotto closer to production, meaning three things: they use it every day and it is
reliable, other people can install it, and its security and privacy story holds up. Running on hosts
other than a Mac (Phase 10) is out of scope for this program.

The work has to happen while the owner is busy on the Mac mini, which has already run out of memory
once. So no issue in this program may need a large model loaded to build or to verify. The owner barely
uses Sotto today, and named three problems when they do: the wake word misses, replies are slow, and tool
use is inconsistent. They could not say where the link to the Mac drops.

## Goals

1. Common requests (timers, alarms, flashlight, media, battery, the time) are answered on the phone in
   under 1 s, online or offline, with no model involved.
2. The phone records why links drop, why the wake word misses, and where each turn's time goes, so later
   fixes are chosen on evidence.
3. The open voice, connection, and plumbing bugs are fixed.
4. The security gaps that matter before other people run Sotto are closed: key rotation and mismatch
   detection, tool exposure gated on the phone's live permission report, tool calls routed to the right
   phone, and a locked store reported as locked.
5. A person other than the owner can install a signed release from the docs and reach a working pairing.

## Non-goals

- Linux and other hosts (#403 to #410).
- Anything that needs a large model to build or verify: prompt and persona changes, the eval suite
  (#399 to #402, #414, #419, #420), `MlxModelClient` (#412), enabling memory recall, and measuring the
  Mac-side model latency. These wait on a "later, when the mini is free" list.
- Sync durability (#433 persistent phone mirror, #434 write-through). The owner did not name lost or
  mismatched chats as a problem; this stays on the backlog.
- New tools, new languages, a lenient or model-based intent matcher.
- The human-only items: the cellular field test (#14, #93), the mini's power and restore drills (#148).

## Anti-goals

- A fast path that carries out the wrong device action. A missed match that goes to the Mac is fine; a
  wrong match is a failure even if every test passes.
- Diagnostics that leave the phone, or that keep audio or message content.
- Any step in the program loading the 31B on the mini while the owner works, including CI.
- A public release that ships the reliability bugs this program exists to fix.

## Constraints

- Verification is unit tests over fakes and seams, the existing CI gates, and on-device checks the
  owner runs by hand (`test:manual`). A check that needs a live model is marked deferred, not skipped.
- The GPU CI workflow (`ci-gpu.yml`) runs on every PR to `main` and loads the live model on the mini. The
  program's first change gates it behind a repository variable that stays off until the owner turns it
  back on.
- The roadmap rules apply: work starts only from an agreed issue whose dependencies are done, and every
  issue passes its gates before Done.
- Component guides (`app/CLAUDE.md` and the others) are read before editing, and every worker brief names
  them.

## Approaches

Three ways to run the program were considered.

- **A. Diagnostics first.** Build the phone log, use Sotto for a week, then rank every fix on the data.
  The best-aimed fixes, but everything stalls for a week, and the owner rarely uses it yet.
- **B. Two streams at once.** Reliability (diagnostics first, then the fast path and the bugs) and
  security hardening run in parallel, since they touch different code. Install-ability comes third.
- **C. Install-ability first.** Ship a signed release early. It moves goal 5 fastest but packages the
  bugs and makes the first outside impression the unreliable version.

**The owner picked B.** It fits the cap of two epic leads at once, and only the order of the late bug
fixes waits on usage data.

## The program

Four epics. Reliability and security run in parallel; install starts when both are done, except the CI
gate, which runs first because it protects the mini. The evidence-driven fixes are a fourth epic that
opens once the diagnostics log has a week of real use behind it, and it does not block install.

### Reliability (daily use)

- **GPU CI off switch.** `ci-gpu.yml` runs only when the repository variable `GPU_CI_ENABLED` is
  `true`. It stays off for this program.
- **Phone diagnostics.** A local, bounded log of link events (dial attempts and failures with their error
  code, reconnects, network type, screen and doze state), wake-word near misses (peak scores that came
  within reach of the threshold, never audio), and per-turn timing (wake to mic open, end of speech to
  final transcript, transcript to first reply byte, first byte to first audio). Shown on a Settings
  screen, exportable by the owner as a text file, wiped by Erase everything. Nothing is sent to the Mac.
- **Fast path**, built from the approved fast-path design
  (`2026-11-06-fast-path-design.md`), split into three issues: the phone matcher and its replies, the Mac
  recording a phone-handled exchange (`POST /v1/local-turns`), and the Mac's template replies for simple
  tool calls. The owner still has to approve that design and pick the media-command reply (a short
  spoken word, or a sound only).
- **Voice bugs:** one voice surface owns the dictation engine (#440); a confirmation question survives a
  configuration change (#441).
- **Connection bugs:** a cancelled data-plane read closes its socket (#448); the tool loop fits Android
  14's foreground-service limits (#438); a retried completion turn is idempotent (#445).
- **Plumbing bugs:** project-less chats stop merging into the launch transcript (#446); importing the
  app stops migrating the real store (#454); the orchestrator logs a sidecar that does not echo the ALPN
  (#443); the flaky `ToolPolicyStoreTest` is fixed (#447).
- Verification uses the existing fake model clients and seams. On-device checks are `test:manual`, run by
  the owner when an issue reaches review.

### Evidence-driven fixes (opens after a week of diagnostics)

- Shorten the recognizer's end-of-speech wait if the timing log shows it dominates.
- Retune the wake threshold or enrollment if near misses cluster.
- Fix whatever pattern the link log shows.

Each gets its design agreed with the owner when the data is in.

### Security hardening

- Unlock-time key mismatch detection (#372 step 1): a sealed canary, `key_mismatch` on a wrong key, and a
  clear phone message.
- Key rotation with a re-encrypt migration (#372 step 2). Verified on a throwaway store; the owner's real
  store is backed up with `deploy/mac-mini/backup.sh` before the first live rotation.
- Tool exposure gated on the live `caps.report` (#437).
- Tool calls routed to the right phone when several are paired (#439).
- An encrypted store booted without its key reports as locked (#442).
- Close #370, which PR #373 already delivered.

### Install-ability

- A self-contained orchestrator build staged into the `.dmg`, so the app no longer needs
  `SOTTO_ORCHESTRATOR_BIN` pointing at a dev venv.
- The first-run wizard gets a model-selection step (#378). It is verified against a small model or a
  fake engine, never by pulling and loading the 31B.
- The app attaches to an existing Ollama or runs an MLX-capable one (#380). The target version for a
  new install is the engine the evaluation pins (0.32.5 today), not the newest release, because newer
  builds break `think: false` for Gemma.
- Pairing shows a per-side "confirmed, waiting for the other device" state (#386).
- A release APK for the phone: `release.yml` builds it and signs it with a new Android release key the
  owner creates and keeps on the `sotto-release` runner in `release.env`, like the Mac signing material.
  The key never goes in the repo or in GitHub secrets.
- First public release: a signed, notarized `.dmg` and the signed APK published on GitHub Releases, the
  update feed live, and a quickstart a stranger can follow. The owner runs the clean-Mac install by
  hand and approves the release.

## Decided by the owner

- "Production" means daily reliability, installable by others, and secure; not Linux.
- No issue may need a large model to build or verify while the owner works on the mini.
- Approach B: reliability and security in parallel, install-ability third.
- Diagnostics go first in reliability, because the owner cannot yet say why links drop or the wake word
  misses.
- The phone APK ships in the first release, signed with a new key held on the release runner.
- Fast-path media commands answer with a sound on success and a short spoken reply only on failure.

## My calls (flagged for review)

- Sync durability (#433, #434) is left out because the owner did not name chat loss as a problem.
- The fast path is three issues, not one, because its design spans the phone, a new Mac route, and the
  Mac's reply path, and each can be reviewed on its own.
- The diagnostics log keeps at most 7 days or 5,000 events, whichever is smaller, and stores no
  transcript text, contact names, or numbers.
- The GPU CI switch is a repository variable rather than deleting the workflow, so turning it back on
  is one setting.
- The canonical roadmap lives at `roadmap/production-readiness/roadmap.json` in the repo; its rendered
  page is generated and not committed.
- The update feed (`appcast.xml`) is a GitHub Release asset, so the feed URL is the stable
  `releases/latest/download/appcast.xml`. No extra hosting.
- The evidence-driven fixes are their own epic so a slow week of usage cannot hold up install.
- Fast-path issues are scheduled after diagnostics, and its design approval is chased now rather than
  when the work reaches it.

## Left to the builder

- The diagnostics storage format and screen layout, within the limits above.
- How the orchestrator is made self-contained (PyInstaller or another bundler), as long as the result is
  signed under the existing hardened-runtime rules.
- The order of issues inside an epic where no dependency forces one.
