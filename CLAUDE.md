# CLAUDE.md

Guidance for Claude Code and other agents working in this repository. This is the
canonical project guide. `AGENTS.md` points here.

## What SOTTO is

A fully private, self-hosted voice assistant and chatbot. A GrapheneOS Android phone
is the microphone and the hands; a Mac mini at home is the brain; a direct,
end-to-end-encrypted peer-to-peer link (iroh, dialed by the Mac's public key, with a
self-hostable relay fallback) is the only network hop between them. No third-party AI provider ever sees the audio, the
text, or the intent. Off-network, a small on-device model still answers.

Read [`docs/index.html`](docs/index.html) (published at https://sotto.doyled-it.com)
for the full design and the reasoning behind every decision. When you implement,
follow the contracts in [`docs/specs/`](docs/specs/) (API and SSE shape, DB, transport,
agent loop, audio, tools, memory, sync, config, test tiers): those are the source of
truth for interface detail. The design page is the intent; when it and the contracts
or this file disagree, the design page wins and the other should be corrected.

## Current status

All seven phases (0-6) are now on `main` (v0.8.0), promoted from their stacked
`milestone/phase-N` branches: the Phase 1 server text loop, the Phase 0 iroh transport
(a Rust `sidecar/` crate plus the orchestrator sidecar client), the Phase 2 Android
client (`app/`), the Phase 3 voice loop and the SwiftUI `mac-app/` supervisor, the
Phase 4 tool/consent/audit system, the Phase 5 packaging surface (Dockerfiles, compose,
CI, AGPL headers), and the Phase 6 global-memory modules. Each phase was reviewed and
its findings fixed before promotion.

Known completeness gaps (present but not yet wired end to end, hence pre-1.0): the tool
dispatcher and audit log are built but not attached to a live endpoint, the memory
capture (write) path is not invoked on a turn, voice turns skip global recall, the
later-phase Android screens have no navigation host, and memory persistence is
in-memory only (no `SqlMemoryStore`). Most work is produced by the autonomous engine
(see "How this repo builds itself").

## Architecture, the short version

Two trusted devices, one link.

- **Phone (`app/`)**: the always-available voice client and the hands. Native Kotlin + Jetpack Compose. Claims the Android assistant role, captures audio, plays audio, runs tool calls as device actions (native APIs and the Shizuku bridge). A thin, smart client.
- **Mac (`server/` + `mac-app/`)**: a stateful inference server on the home LAN. Runs the models (Gemma 4 via Ollama/MLX, Parakeet STT, Kokoro TTS) and owns the canonical chat/project/memory store. The `mac-app/` SwiftUI menu-bar app supervises the native services.
- **Orchestrator (`server/orchestrator/`)**: the Python FastAPI brain and the contract everything else is built around. The HTTP layer stays thin: routes in `main.py`/`rest.py`, streaming in `sse.py`, the agent loop in `agent.py`, the model-client boundary in `model/`, persistence behind `store.py` and `sql_store.py` (SQLite default, Postgres variant) with Alembic `migrations/`, config in `config.py`, tool registry in `tools.py`, error envelope in `errors.py`.

The voice assistant and the text chatbot are the same conversation engine with
different front ends. A voice turn is a chat turn whose input arrived as audio and
whose reply is spoken.

### Request lifecycle

Wake, capture until silence (VAD), ship compressed audio over the link. The Mac
transcribes (STT), reasons (LLM, optionally calling back to run a tool), then streams
spoken audio home (TTS). The key trick: **TTS streams**. The system does not wait for
the full LLM response; tokens pipe into Kokoro sentence-by-sentence so the first words
are audible while the model is still generating. The model is prompted for plain
speech only, no markdown, so nothing pollutes the spoken output.

### Repository layout

```
sotto/
├── app/                  # Android client (Kotlin + Jetpack Compose)
├── sidecar/              # Rust iroh transport sidecar (dial by public key, SAS pairing, trust store)
├── server/
│   ├── orchestrator/     # Python FastAPI service: agent loop, tools, voice, memory, sidecar client
│   │   ├── src/orchestrator/  # main, rest, sse, agent, model/, store, sql_store, tools, audit, voice, audio, memory*, embedding, vector_index, sidecar/
│   │   ├── migrations/   # Alembic (DATABASE_URL selects SQLite or Postgres)
│   │   └── tests/
│   ├── tts/              # Kokoro-FastAPI
│   ├── stt/              # whisper.cpp server (Parakeet runs native on the Mac)
│   └── docker-compose.yml
├── mac-app/              # SwiftUI menu-bar supervisor for the native services
├── deploy/               # compose.linux-nvidia.yml (full in-container GPU)
├── docs/
│   ├── index.html        # design + docs site (GitHub Pages, sotto.doyled-it.com)
│   └── specs/            # implementation contracts: the source of truth when building
├── automation/           # the autonomous build engine (see below)
├── scripts/              # repo tooling (per-file AGPL license headers)
├── VERSION               # single source of truth for the project version
└── CHANGELOG.md
```

## How this repo builds itself

The roadmap is executed by an autonomous engine in [`automation/`](automation/),
usually running on the Mac mini. Understand this before touching the repo, so you work
with it, not against it:

- Work is GitHub issues grouped into milestones (Phase 0-6). `automation/next_issue.py` picks the next ready issue; `automation/STATE.json` is the kill switch (`paused`) and a milestone floor that falls through to later phases as each drains.
- Each issue is implemented on a `feat/...` branch, then squash-merged into a **stacked `milestone/phase-N` integration branch** (phase-N is branched off phase-(N-1)), never straight to `main`.
- Promotion `milestone/phase-N -> main` is a **human-reviewed, non-blocking** PR: the engine keeps building the next phase without waiting for the review.
- Non-trivial engine decisions that want human eyes are logged in pinned issue **#98** (the Decision Log).
- Start with `automation/README.md`, `FLOW.md`, and `playbook.md`. Respect the `status:*` labels and the branch model; do not hand-edit `VERSION` (the release workflow owns it) or race the engine on an in-progress issue.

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

# live model-serving tests (fast tier), self-hosted Mac only (ci-gpu.yml)
uv run pytest -m gpu          # needs a real Ollama with the fast tier pulled

# iroh sidecar (Rust):   cd sidecar && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
# app (Kotlin):          cd app && ./gradlew ktlintCheck detekt test
# mac-app (Swift):       cd mac-app && swiftformat --lint . && swiftlint && swift test
```

The cloud `ci.yml` Python gate is the required check. `ci-gpu.yml` is a supplementary,
hardware-backed signal that runs on the self-hosted mini when it is online.

## Conventions

- **Python**: use `uv` for everything (`uv add`, `uv run`). `ruff` is the source of truth for formatting and linting. Target 3.13+. Modern typing only (`list[T]`, `dict[K, V]`, `str | None`, `type` aliases). Google-style docstrings with an **"Arguments:"** section (not "Args:"). Type hints in signatures, never in docstrings. Keep the HTTP layer thin; the agent loop, model client, store, and tools live in their own modules (see Architecture).
- **Naming**: name a component by its local role. The orchestrator package is `orchestrator`, not `sotto_orchestrator`; the repo already implies `sotto`. Do not redundantly prefix package, module, or directory names with the project name. A distribution/artifact name may keep the prefix (PyPI dist `sotto-orchestrator`) since that context is lost once packaged.
- **Kotlin** (`app/`): Jetpack Compose + Material 3, unidirectional state (MVI). A ViewModel exposes one immutable `UiState` as a `StateFlow`; one-shot effects travel on a separate event channel. The voice loop is an explicit state machine (Idle, Listening, Transcribe, Thinking, Speaking, Executing) where every active state owns a coroutine scope so a barge-in tears it down and returns to Idle.
- **Prose**: no em dashes anywhere (comments, docs, commit messages, issue and PR text). Use a period, comma, or parentheses instead. This applies to anything you write, including text drafted by subagents.

## Commits, branches, versioning

- Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `chore`, `ci`, `build`). Breaking change: `!` after the type or a `BREAKING CHANGE:` footer.
- Never commit or push directly to `main`. Work on `feat/...` branches merged into the stacked `milestone/phase-N` integration branches; `main` advances only via reviewed `phase-N -> main` PRs (see "How this repo builds itself").
- Do not reference AI tooling, Claude, or automated attribution in commit messages.
- The version lives only in the top-level `VERSION` file. Do not edit it by hand. On merge to `main`, the `Version Bump` workflow reads the PR's `version:major` / `version:minor` / `version:patch` label, bumps `VERSION`, syncs `server/orchestrator/src/orchestrator/__about__.py`, updates `CHANGELOG.md`, and tags. A PR with no `version:*` label merges without a bump.
- Keep `.pre-commit-config.yaml`, the CI jobs in `.github/workflows/`, and the gate commands in `CONTRIBUTING.md` in sync in the same commit when any of them change.

## Gotchas

- **Docker on macOS cannot access the Apple GPU.** This is a Hypervisor.framework limitation, not an Ollama bug, and it shapes the whole deployment. The model engine runs natively (Metal); only the non-GPU services are containerized. On a Mac, containers reach host-native Ollama via `OLLAMA_HOST=http://host.docker.internal:11434`. On Linux + NVIDIA, everything runs in-container with GPU. That is why there are two deploy paths.
- **The transport is iroh, app-level, not a VPN.** The link runs inside the app over QUIC, dialed by the Mac's public key, so it consumes no Android system VPN slot and needs no TUN device or elevated networking. The user can run any commercial VPN (or none) for general traffic and split-tunnel-exclude the SOTTO app to keep the path direct. Anonymizing general internet traffic is a separate, optional concern, not part of the link. Do not reintroduce a system-VPN dependency (no Tailscale, no mandatory exit node); that was an earlier design that iroh replaced.
- **No public attack surface.** Peers authenticate each other directly by public key; there is no hosted control plane brokering keys (you hold them). The only optional infrastructure is a relay used when two peers cannot punch a direct path, and it forwards ciphertext only. The Mac exposes no internet-facing endpoint. Do not add one.
- **Audio is ephemeral.** Transcribe, act, discard. Only the rolling text context is kept. Do not add audio persistence.
- **Tools are opt-in and two-tier.** Only enabled tools are passed to the model as callable function schemas. Disabled tools reach the model as name and one-line description only, never callable. Every tool maps to a real Android permission or Shizuku grant, carries a risk tier, and is off by default. High-risk tools require per-use confirmation. Per-project overrides apply.
- **Models are Gemma 4** (real; released April 2026), served on the mini as the **MLX variants** (`...-mlx`) for Apple Silicon acceleration, behind the orchestrator's Ollama-compatible API (the design's "Ollama then MLX on the hot path"). Quality tier (31B dense) and fast tier (26B MoE) at **Q4**, not q8, so both stay resident alongside the speech stack on the 48GB box; `gemma4:e4b` is the phone's on-device fallback. The exact tags live in config / the `ModelRouter` table (verified in #91), never hardcoded in the loop, so the plain `gemma4:*` strings still shown in `config.py` defaults and the specs are placeholders that the deploy config overrides with the real `-mlx` tags. Do not assume post-cutoff models do not exist; verify tags before changing them.
- **Pages is public even though the repo is private.** Anything in `docs/` is world-readable once published. Do not put anything sensitive there.
- `CLAUDE.md` is intentionally tracked in this repo via a `!CLAUDE.md` negation in `.gitignore`, which overrides the global ignore. Keep it that way.
