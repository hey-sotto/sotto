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
for the full design with diagrams and the reasoning behind every decision. When the
architecture below and the design page disagree, the design page is the intent and
this file should be corrected.

## Architecture, the short version

Two trusted devices, one tunnel.

- **Phone (`app/`)**: the always-available voice client and the hands. Native Kotlin + Jetpack Compose. Claims the Android assistant role, captures audio, plays audio, runs tool calls as device actions (native APIs and the Shizuku bridge). A thin, smart client.
- **Mac (`server/` + `mac-app/`)**: a stateful inference server on the home LAN. Runs the models (Gemma via Ollama/MLX, Parakeet STT, Kokoro TTS) and owns the canonical chat/project/memory store. The `mac-app/` SwiftUI menu-bar app supervises the native services.
- **Orchestrator (`server/orchestrator/`)**: the Python FastAPI brain. Drives the agent loop, owns the store, and exposes an OpenAI-compatible API that the phone talks to over the iroh link. This is the contract everything else is built around.

The voice assistant and the text chatbot are the same conversation engine with
different front ends. A voice turn is a chat turn whose input arrived as audio and
whose reply is spoken.

### Request lifecycle

Wake, capture until silence (VAD), ship compressed audio through the tunnel. The Mac
transcribes (STT), reasons (LLM, optionally calling back to run a tool), then streams
spoken audio home (TTS). The key trick: **TTS streams**. The system does not wait for
the full LLM response; tokens pipe into Kokoro sentence-by-sentence so the first words
are audible while the model is still generating. The model is prompted for plain
speech only, no markdown, so nothing pollutes the spoken output.

### Repository layout

```
sotto/
├── app/                  # Android client (Kotlin + Jetpack Compose) -- plans for now
├── server/
│   ├── orchestrator/     # Python FastAPI: agent loop + chat/project/memory store
│   ├── tts/              # Kokoro-FastAPI
│   ├── stt/              # whisper.cpp server (Parakeet runs native on the Mac)
│   └── docker-compose.yml
├── mac-app/              # SwiftUI menu-bar supervisor -- plans for now
├── deploy/
│   └── compose.linux-nvidia.yml   # full in-container GPU
├── docs/                 # design + docs site (GitHub Pages, custom domain)
├── VERSION               # single source of truth for the project version
└── CHANGELOG.md
```

## Build and test

Today only `server/orchestrator/` has runnable code. Run the gate for the component
you touch; these are exactly what CI runs.

```bash
# server/orchestrator  (Python 3.13+, uv)
cd server/orchestrator
uv sync --extra dev
uv run ruff format --check .
uv run ruff check .
uv run pytest

# app  (once the Gradle project exists)
./gradlew ktlintCheck detekt test

# mac-app  (once the Swift package exists)
swiftformat --lint . && swiftlint && swift test
```

## Conventions

- **Python**: use `uv` for everything (`uv add`, `uv run`). `ruff` is the source of truth for formatting and linting. Target 3.13+. Modern typing only (`list[T]`, `dict[K, V]`, `str | None`, `type` aliases). Google-style docstrings with an **"Arguments:"** section (not "Args:"). Type hints in signatures, never in docstrings. Keep the HTTP layer thin; the agent loop (`agent.py`) and store (`store.py`) live in their own modules.
- **Naming**: name a component by its local role. The orchestrator package is `orchestrator`, not `sotto_orchestrator`; the repo already implies `sotto`. Do not redundantly prefix package, module, or directory names with the project name. A distribution/artifact name may keep the prefix (PyPI dist `sotto-orchestrator`) since that context is lost once packaged.
- **Kotlin** (`app/`): Jetpack Compose + Material 3, unidirectional state (MVI). A ViewModel exposes one immutable `UiState` as a `StateFlow`; one-shot effects travel on a separate event channel. The voice loop is an explicit state machine (Idle, Listening, Transcribe, Thinking, Speaking, Executing) where every active state owns a coroutine scope so a barge-in tears it down and returns to Idle.
- **Prose**: no em dashes anywhere (comments, docs, commit messages, issue and PR text). Use a period, comma, or parentheses instead. This applies to anything you write, including text drafted by subagents.

## Commits, branches, versioning

- Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `chore`, `ci`, `build`). Breaking change: `!` after the type or a `BREAKING CHANGE:` footer.
- Never commit to `main`. Branch as `feat/...` or `fix/...`.
- Do not reference AI tooling, Claude, or automated attribution in commit messages.
- The version lives only in the top-level `VERSION` file. Do not edit it by hand. On merge to `main`, the `Version Bump` workflow reads the PR's `version:major` / `version:minor` / `version:patch` label, bumps `VERSION`, syncs `server/orchestrator/src/orchestrator/__about__.py`, updates `CHANGELOG.md`, and tags. A PR with no `version:*` label merges without a bump.
- Keep `.pre-commit-config.yaml`, the CI jobs in `.github/workflows/`, and the gate commands in `CONTRIBUTING.md` in sync in the same commit when any of them change.

## Gotchas

- **Docker on macOS cannot access the Apple GPU.** This is a Hypervisor.framework limitation, not an Ollama bug, and it shapes the whole deployment. The model engine runs natively (Metal); only the non-GPU services are containerized. On a Mac, containers reach host-native Ollama via `OLLAMA_HOST=http://host.docker.internal:11434`. On Linux + NVIDIA, everything runs in-container with GPU. That is why there are two deploy paths.
- **The transport is iroh, app-level, not a VPN.** The link runs inside the app over QUIC, dialed by the Mac's public key, so it consumes no Android system VPN slot and needs no TUN device or elevated networking. The user can run any commercial VPN (or none) for general traffic and split-tunnel-exclude the SOTTO app to keep the path direct. Anonymizing general internet traffic is a separate, optional concern, not part of the link. Do not reintroduce a system-VPN dependency (no Tailscale, no mandatory exit node); that was an earlier design that iroh replaced.
- **No public attack surface.** Peers authenticate each other directly by public key; there is no hosted control plane brokering keys (you hold them). The only optional infrastructure is a relay used when two peers cannot punch a direct path, and it forwards ciphertext only. The Mac exposes no internet-facing endpoint. Do not add one.
- **Audio is ephemeral.** Transcribe, act, discard. Only the rolling text context is kept. Do not add audio persistence.
- **Tools are opt-in and two-tier.** Only enabled tools are passed to the model as callable function schemas. Disabled tools reach the model as name and one-line description only, never callable. Every tool maps to a real Android permission or Shizuku grant, carries a risk tier, and is off by default. High-risk tools require per-use confirmation. Per-project overrides apply.
- **Pages is public even though the repo is private.** Anything in `docs/` is world-readable once published. Do not put anything sensitive there.
- `CLAUDE.md` is intentionally tracked in this repo via a `!CLAUDE.md` negation in `.gitignore`, which overrides the global ignore. Keep it that way.
