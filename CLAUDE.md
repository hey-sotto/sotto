# CLAUDE.md

Guidance for Claude Code and other agents working in this repository. This is the
canonical project guide. `AGENTS.md` points here.

## What sotto is

A fully private, self-hosted voice assistant and chatbot. A GrapheneOS Android phone
is the microphone and the hands; a Mac mini at home is the brain; a direct,
end-to-end-encrypted peer-to-peer link (iroh, dialed by the Mac's public key, with a
self-hostable relay fallback) is the only network hop between them. No third-party AI
provider ever sees the audio, the text, or the intent. Off-network, a small on-device
model still answers.

Read [`docs/index.html`](docs/index.html) (published at https://sotto.doyled-it.com)
for the full design and the reasoning behind every decision. When you implement,
follow the contracts in [`docs/specs/`](docs/specs/) (API and SSE shape, DB, transport,
agent loop, audio, tools, memory, sync, config, test tiers): those are the source of
truth for interface detail. The design page is the intent; when it and the contracts
or this file disagree, the design page wins and the other should be corrected.

## Component guides (read before you change code)

Each component has its own `CLAUDE.md` with its invariants, traps, and open gaps. This
file stays short; the detail lives there.

| Working in | Read first |
|---|---|
| `app/` (Android phone) | [`app/CLAUDE.md`](app/CLAUDE.md) |
| Phone voice: `voice/`, `ui/voice/`, `assist/`, `WakeWordService.kt`, spoken confirmation | [`app/.../sotto/voice/CLAUDE.md`](app/app/src/main/java/com/doyledit/sotto/voice/CLAUDE.md), after `app/CLAUDE.md` |
| Phone outbox: `outbox/`, reporting phone-handled exchanges to the Mac (`ConversationViewModel.reportToMac`) | [`app/.../sotto/outbox/CLAUDE.md`](app/app/src/main/java/com/doyledit/sotto/outbox/CLAUDE.md), after `app/CLAUDE.md` |
| `server/orchestrator/` (Python brain) | [`server/orchestrator/CLAUDE.md`](server/orchestrator/CLAUDE.md) |
| Model evaluation: `server/orchestrator/src/orchestrator/eval/`, `server/orchestrator/eval/`, `scripts/eval_*`, `scripts/prompt_notes_*`, `docs/evaluations*.html` | [`server/orchestrator/src/orchestrator/eval/CLAUDE.md`](server/orchestrator/src/orchestrator/eval/CLAUDE.md) |
| `mac-app/` (SwiftUI app, packaging, release) | [`mac-app/CLAUDE.md`](mac-app/CLAUDE.md) |
| `sidecar/` (Rust iroh transport) | [`sidecar/CLAUDE.md`](sidecar/CLAUDE.md) |
| `deploy/` (mini ops, CI runners, sitrep, SearXNG) | [`deploy/CLAUDE.md`](deploy/CLAUDE.md) |

Claude Code loads a nested `CLAUDE.md` on its own when it reads a file in that
directory, but not when code arrives some other way (a CodeGraph query, a grep, a
subagent). So:

- **Before editing anything under one of those directories, Read its guide**, even if
  you think it is already loaded. A change that spans components reads every guide it
  touches (a sync or tools change usually touches `app/`, `server/orchestrator/` and
  `sidecar/`).
- **Every subagent or worker brief names the guides for the files it will touch** and
  tells the worker to read them first. A worker never inherits this context.

## Current status

All seven phases (0-6) are on `main`. The Mac brain (orchestrator + sidecar) is
substantially complete and wired end to end; the phone app, the Mac app, and the iroh
link all work against it. The project is pre-1.0. The version lives in `VERSION`, do
not read a number off this file. Most work is produced by the autonomous engine (see
"How this repo builds itself"), and the open GitHub issues and milestones are the
authority on status when this section and they disagree.

Active program: production readiness without large models (epics #459 to #462). Its
canonical plan is [`roadmap/production-readiness/roadmap.json`](roadmap/production-readiness/roadmap.json)
and its design is `docs/superpowers/specs/2026-11-25-production-readiness-design.md`. Work
only from an issue on that roadmap whose dependencies are done, and keep large-model work
off it.

The remaining gaps cluster on the phone edge and in packaging. Each component guide
lists its own open gaps in detail; the headline ones:

- Tools: `app_control` / `set_location_mode` (Shizuku) have no executor yet (#240).
- Sync: the phone mirror is in-memory only and backfills each launch; projects, chats,
  messages and memories are not yet written through the change log (#285).
- Memory: off by default; settle the persona's handling of recall hits, with a live
  eval, before enabling it on the mini.
- Packaging: Ollama is not vendored, and no release feed is published yet (#244, #304).
- Data at rest: the Mac refuses a wrong key at unlock (`409 key_mismatch`) and the phone shows a
  Restore or Retry message in Settings and on each chat turn. Rotation runs from the phone's
  Settings (`POST /v1/rotate-key`). A `SOTTO_STORE_KEY` held at startup is checked against the
  canary (#311, #314).
- Ops: the human half of mini durability (power, auto-login, first tested restore, #148).

## Architecture, the short version

Two trusted devices, one link.

- **Phone (`app/`)**: the always-available voice client and the hands. Native Kotlin +
  Jetpack Compose. Claims the Android assistant role, runs on-device STT/TTS and wake
  word, and runs tool calls as device actions (native APIs and the Shizuku bridge).
- **Mac (`server/` + `mac-app/`)**: a stateful inference server on the home LAN. Runs
  the model (Gemma 4 via Ollama/MLX) and owns the canonical chat/project/memory store.
  The `mac-app/` SwiftUI Dock app is the workspace (Chats, Projects, Memory, Models,
  Services, Devices, Settings) plus a menu-bar companion that installs and supervises
  the native services as launchd agents. It reaches the orchestrator over loopback,
  never through iroh.
- **Orchestrator (`server/orchestrator/`)**: the Python FastAPI brain and the contract
  everything else is built around. The HTTP layer stays thin: routes in
  `main.py`/`rest.py`, streaming in `sse.py`, the agent loop in `agent.py`, the
  model-client boundary in `model/`, persistence behind `store.py` and `sql_store.py`
  (SQLite default, Postgres variant) with Alembic `migrations/`, config in `config.py`,
  tool registry in `tools.py`, error envelope in `errors.py`.
- **Sidecar (`sidecar/`)**: the Rust iroh transport on both ends: dial by public key,
  SAS pairing, the trust store, and the ALPN planes (`sotto/data/1`, `sotto/ctrl/1`,
  `sotto/sync/1`).

The voice assistant and the text chatbot are the same conversation engine with
different front ends. A voice turn is a chat turn whose input arrived as audio and
whose reply is spoken. On the phone, a wake or assist gesture opens a voice turn,
on-device STT transcribes, the text goes to the Mac over the link, and the reply
streams back sentence by sentence into on-device TTS, so the first words are audible
while the model is still generating. The model is prompted for plain speech only when a
reply will be spoken.

### Repository layout

```
sotto/
├── app/                  # Android client (Kotlin + Jetpack Compose)
├── sidecar/              # Rust iroh transport sidecar
├── server/
│   ├── orchestrator/     # Python FastAPI service (src/orchestrator, migrations/, tests/, eval/)
│   ├── tts/              # Kokoro-FastAPI
│   ├── stt/              # whisper.cpp server
│   └── docker-compose.yml
├── mac-app/              # SwiftUI Dock app + menu-bar supervisor, packaging
├── deploy/               # compose.linux-nvidia.yml, ci-runners/, sitrep/, mac-mini/, searxng/
├── docs/
│   ├── index.html        # design + docs site (GitHub Pages, sotto.doyled-it.com)
│   └── specs/            # implementation contracts: the source of truth when building
├── brand/                # logo sources and icon build script
├── automation/           # the autonomous build engine (see below)
├── scripts/              # repo tooling (license headers, eval and tuning scripts)
├── VERSION               # single source of truth for the project version
└── CHANGELOG.md
```

## How this repo builds itself

The roadmap is executed by an autonomous engine in [`automation/`](automation/),
usually running on the Mac mini. Understand this before touching the repo, so you work
with it, not against it:

- Work is GitHub issues grouped into milestones. `automation/next_issue.py` picks the next ready issue; `automation/STATE.json` is the kill switch (`paused`) and a milestone floor that falls through to later phases as each drains.
- Each issue is implemented on a `feat/...` branch, then merged into a **stacked `milestone/phase-N` integration branch**, never straight to `main`. The repo allows **merge commits only** (squash and rebase are disabled), so `run_engine.sh` merges with `--merge`; do not switch it to `--squash`/`--rebase`, those calls fail and halt the engine.
- Promotion `milestone/phase-N -> main` is a **human-reviewed, non-blocking** PR. **Issue-closing happens there, not on the feat PRs**: a feat PR merges into a non-default branch, so its `Closes #N` does nothing. Feat PRs say `Part of #N`, and the promotion PR body lists `Closes #N` for every finished issue. Do not hand-close milestone-merged issues.
- `automation/promote_milestone.sh <N>` opens a promotion only when every open issue in the milestone is `status:done` (or an epic whose sub-issues are finished). `--dry-run`, `--all`, `--auto` and `--force` are documented in the script. It never merges by itself.
- Non-trivial engine decisions that want human eyes are logged in the pinned issue titled "Decision Log". The engine finds it by title, so create it before the first run.
- Start with `automation/README.md`, `FLOW.md`, and `playbook.md`. Respect the `status:*` labels and the branch model; do not hand-edit `VERSION` or race the engine on an in-progress issue.

## Build and test

Run the gate for the component you touch; the Python one matches the required CI
(`.github/workflows/ci.yml`).

```bash
# server/orchestrator (Python 3.13+, uv) - the required gate
cd server/orchestrator
uv sync --extra dev
uv run ruff format --check .
uv run ruff check .
uv run pytest                 # defaults to -m 'not gpu': no model, GPU, or network needed

# live model-serving tests, self-hosted Mac only (ci-gpu.yml in the private sotto-ops repo)
uv run pytest -m gpu          # needs a real Ollama; reuses the loaded chat model, else the recommended one

# iroh sidecar (Rust):   cd sidecar && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
# app (Kotlin):          cd app && ./gradlew ktlintCheck detekt test
# mac-app (Swift):       cd mac-app && swiftformat --lint . && swiftlint && swift test
```

On `main`, the required checks are the `ci.yml` **`CI gate`** job and **`CLAUDE.md
updated`**. `CI gate` is an aggregate: it depends on every component gate (the
always-run Python gate plus the path-filtered Rust, Android, Swift, relay, integration,
and docs gates) and passes only if each one succeeded or was skipped as not applicable.
This repo has no self-hosted job (a runner serves private repositories only). The GPU suite
and the release run from the private `sotto-ops` repo, which checks this one out at a pinned
SHA. Its `ci-gpu.yml` is a supplementary hardware signal on the mini: a daily poll of `main`
(only when `GPU_CI_ENABLED` is `true` there) or a manual dispatch, because it loads the served
model on the owner's working machine. It sets no `SOTTO_MODEL` on purpose (a fixed tag left a
second model resident beside the served one); do not put one back.

## Conventions

- **Python**: use `uv` for everything (`uv add`, `uv run`). `ruff` is the source of truth for formatting and linting. Target 3.13+. Modern typing only (`list[T]`, `dict[K, V]`, `str | None`, `type` aliases). Google-style docstrings with an **"Arguments:"** section (not "Args:"). Type hints in signatures, never in docstrings. Keep the HTTP layer thin.
- **Naming**: name a component by its local role. The orchestrator package is `orchestrator`, not `sotto_orchestrator`. Do not prefix package, module, or directory names with the project name. A distribution name may keep the prefix (PyPI dist `sotto-orchestrator`).
- **Kotlin** (`app/`): Jetpack Compose + Material 3, unidirectional state (MVI). See `app/CLAUDE.md`.
- **Prose**: no em dashes anywhere (comments, docs, commit messages, issue and PR text). Use a period, comma, or parentheses instead. This applies to text drafted by subagents too.
- **Branding**: the product name is always lowercase, **sotto**, wherever a person sees it: the logo wordmark, app labels, UI copy, notifications, errors, docs and prose, including at the start of a sentence ("sotto runs on your Mac."). There is no capitalized or all-caps form. Identifiers keep their casing (`SottoTheme`, `SOTTO_*`, `X-Sotto-*` headers, the `SOTTO` data directory, license headers). Text the model reads (persona and system prompts, the `[sotto: ...]` turn note, the phone's on-device persona) uses the same lowercase form. Palette: amber `#FFB454` primary on near-black `#0B0D10`, teal `#5FD3C4` for connected/safe, coral `#FF8C6B` for sensitive/error (system UI only, never in the logo). The Android theme (`SottoTheme`/`Color.kt`) and `docs/index.html` must stay in sync.
- **Logo**: the source of truth is [`brand/`](brand/) (`brand/README.md` is the guide, `brand/*.svg` the sources, `brand/build-icons.sh` regenerates the rasters). It is wired into the macOS app icon, the Android launcher, the docs site, and both sitrep dashboards. The macOS menu-bar item stays the live `WaveformGlyph`, not the static mark.

## Commits, branches, versioning

- Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `chore`, `ci`, `build`). Breaking change: `!` after the type or a `BREAKING CHANGE:` footer.
- Never commit or push directly to `main`. Work on `feat/...` branches merged into the stacked `milestone/phase-N` branches; `main` advances only via reviewed PRs.
- Do not reference AI tooling, Claude, or automated attribution in commit messages.
- The version lives only in `VERSION`. Do not edit it by hand. On merge to `main`, the `Version Bump` workflow reads the PR's `version:major|minor|patch` label, bumps `VERSION`, syncs `server/orchestrator/src/orchestrator/__about__.py`, updates `CHANGELOG.md`, and tags. The Android app derives `versionName`/`versionCode` from `VERSION` at configure time; do not re-hardcode it. It runs on the push to `main` (never a `pull_request` event, which would run the pull request's own copy of the file) and pushes over SSH with the `RELEASE_DEPLOY_KEY` deploy key, a secret of the `version-bump` environment that only `main` may use; the `main` and `v-tags-create` rulesets let deploy keys bypass. If releases stop tagging, check that secret, the environment's branch policy and those two bypass entries.
- Keep `.pre-commit-config.yaml`, the CI jobs in `.github/workflows/`, and the gate commands in `CONTRIBUTING.md` in sync in the same commit when any of them change.
- Per-file AGPL-3.0 headers are enforced by the `license-headers` pre-commit hook and by `test_license_headers.py` in the Python gate. Stamp new files with `python scripts/license_headers.py --apply`.

### Keep the CLAUDE.md files current

- **Every PR updates the `CLAUDE.md` nearest the code it changes** (this file or a component guide), unless it genuinely has nothing to record. Then add `[skip claude-md]` to the PR title or body and say why.
- **Replace, do not append.** Record current behavior, invariants, traps, and open gaps. Do not record history ("landed in #NNN", "earlier drafts said"); git and the issues hold that. When a gap closes, delete its line. When detail restates a spec, point to the spec section instead.
- **Size caps**: this file stays under 300 lines and each component guide under 400. The **`CLAUDE.md updated`** check (`.github/workflows/claude-md-check.yml`) enforces both, and passes a PR that touches any `CLAUDE.md`. If a guide hits its cap, prune it; do not raise the cap.
- **Autonomous-engine PRs.** The engine updates the relevant guide when an issue warrants it (see `automation/engine-prompt.txt`); otherwise `automation/run_engine.sh` appends `[skip claude-md]`. It must not invent trivial edits to satisfy the gate.

## Gotchas

These apply across the repo. Component-specific traps are in the component guides.

- **Docker on macOS cannot access the Apple GPU** (a Hypervisor.framework limitation). The model engine runs natively (Metal); only non-GPU services are containerized, reaching host Ollama via `OLLAMA_HOST=http://host.docker.internal:11434`. On Linux + NVIDIA everything runs in-container. That is why there are two deploy paths.
- **CI jobs on Linux stay safe to run twice at once.** A GitHub-hosted runner is one job per VM, so a clash cannot happen there, but a self-hosted runner shares one host Docker daemon with host networking. CI compose stacks therefore keep publishing no ports (`ports: !reset []`) and probe from inside the compose network; ports are read back from the job (`job.services.postgres.ports['5432']`, `docker port`); names, tags and projects carry `${{ github.run_id }}-${{ github.run_attempt }}`. Do not remove these. `server/orchestrator/tests/test_ci_concurrency.py` enforces this.
- **Workflow actions are SHA-pinned.** Every `uses:` in `.github/workflows` is `@<40-hex commit> # vX.Y.Z`; `server/orchestrator/tests/test_ci_hardening.py` fails on a tag or branch ref. To bump one, resolve the new commit with `gh api repos/<owner>/<action>/commits/<tag> --jq .sha`. The repo's Actions policy is `selected` with SHA pinning required, so a composite action that itself uses a tag ref (`upload-pages-artifact` v3 used `upload-artifact@v4`) is refused, and every nested action must be on the allow list too: read the action's `action.yml` before bumping, and add new entries with `settings.sh enable-actions`. `docker-images.yml` also keeps provenance, SBOM and build-record upload off, and gives each image build its own `gha` cache scope so the four builds do not evict one another.
- **CI runs on GitHub-hosted runners.** Every job in `ci.yml` and the other PR workflows is `ubuntu-latest` (Android gate included) or `macos-15-intel` (the Swift gate: hosted arm64 runners were short on capacity; the job comment in `ci.yml` records when that image ends), each with a `timeout-minutes`. There is no `self-hosted` label and no `CI_RUNNER_*` variable; `test_ci_hosted_runners.py` enforces it. The self-hosted pool (GPU suite, signed release) belongs to the sotto-ops repo; `ci-gpu.yml` and `release.yml` live there, and the test fails if either returns here. swiftformat and swiftlint are pinned release binaries with a sha256 in `ci.yml`; bump version and checksum together. The relay gate waits with `docker compose up --wait` on the container's own healthcheck; do not go back to a host-side `curl` probe.
- **The transport is iroh, app-level, not a VPN.** It needs no Android VPN slot, TUN device, or elevated networking, so the user can run any VPN for other traffic. Do not reintroduce a system-VPN dependency (no Tailscale, no mandatory exit node).
- **No public attack surface.** Peers authenticate each other by public key with no hosted control plane. The only optional infrastructure is a relay that forwards ciphertext. The Mac exposes no internet-facing endpoint. Do not add one.
- **Audio is ephemeral.** Transcribe, act, discard. Only the rolling text context is kept. Do not add audio persistence.
- **No phone number reaches the Mac from the phone.** Contacts resolve on the phone; the resolved number lives only in what the phone executes and shows. See `app/CLAUDE.md`.
- **Models are Gemma 4** (real, released April 2026; verify tags before changing them). sotto runs one server model, by default `gemma4:31b-mlx` at Q4, and the phone keeps `gemma4:e4b` on-device. Never hardcode the server tag in the loop, and never name the recommended model in code anywhere but `eval/comparison/v1/comparison.json` (with `verdict.DEFAULT_RECOMMENDED` as its fallback; `docs/quickstart.md` carries a test-guarded copy). The mini's model must be an `*-mlx` tag on an MLX-capable Ollama, and the mini is pinned to Ollama 0.40.21 (`pinned_engine` in `comparison.json`). The pin moves only through the weekly autobump PR (`deploy/CLAUDE.md`, `server/orchestrator/src/orchestrator/eval/CLAUDE.md`). Details in `server/orchestrator/CLAUDE.md`.
- **Everything is public.** The repo and the Pages site are world-readable, and so are issues, PRs and Actions logs. Do not put anything sensitive in `docs/`, a commit, a workflow log or an issue.
- **The download page is `docs/download.html`.** Its buttons call the GitHub `releases/latest` API from one inline script and pick `Sotto-X.Y.Z.dmg` and `sotto-X.Y.Z.apk`; with no JS, a failed request or no release they keep the releases-page href. The Google Play card shows "Coming soon" until `PLAY_STORE_LIVE` in that script is flipped. No third-party script is allowed there (`test_download_page.py`). The Homebrew cask kit is `packaging/homebrew/` (unpublished).
- **The `CLAUDE.md` files are tracked** via a `!CLAUDE.md` negation in `.gitignore` that overrides the global ignore. Keep it that way.
