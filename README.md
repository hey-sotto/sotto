<div align="center">

# sotto

**A fully private, self-hosted voice assistant and chatbot.**

The GrapheneOS phone is the microphone and the hands. A Mac mini at home is the brain.
An end-to-end encrypted tunnel joins them. No cloud AI provider ever sees your audio,
your text, or your intent.

[Design and docs](https://sotto.doyled-it.com) · [Roadmap](#roadmap) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

</div>

---

> Codename sotto, from *sotto voce*, "in a low voice."

sotto is two trusted devices and one tunnel. A native Android app on a GrapheneOS
phone captures speech and runs actions; a Mac mini runs the models and holds the
canonical conversation store; iroh is the only network hop between them, a direct,
end-to-end-encrypted peer-to-peer link the app dials by the Mac's public key, with a
self-hostable relay as fallback. Off-network, a small on-device model still answers,
so the assistant degrades instead of dying.

## Why it exists

- **Zero third-party AI exposure.** Audio and transcripts never leave hardware you control.
- **Real actions, not just chat.** Send a message, set a timer, read a notification, query your own data, all under permissions you flip on yourself.
- **An always-on appliance.** Small, silent, and cheap to leave running.
- **GrapheneOS-native.** No root, no bootloader unlock. The security model stays intact.
- **Self-hostable by anyone.** A one-command stack so others can run it too.

## The stack at a glance

| Layer | Choice |
| --- | --- |
| Compute | Mac mini M4 Pro, 48GB unified memory |
| Brain | Gemma 4, one model on the Mac (the recommended one is chosen by evaluation), E4B on-device fallback |
| Serving | Ollama, graduating to MLX on the hot path (native Metal) |
| Speech to text | Parakeet TDT 0.6B v2 through sherpa-onnx on the Mac CPU, whisper.cpp fallback |
| Text to speech | Kokoro, streamed faster than real time |
| Transport | iroh: a direct, end-to-end-encrypted P2P link to the Mac, dialed by public key, with a self-hostable relay fallback. No VPN required. |
| Client | Native Kotlin + Jetpack Compose, claims the Android assistant role |
| Elevated actions | Shizuku (ADB-level, no root) |
| Self-host | Native Mac menu-bar app, or `docker compose up` |

The full design, with diagrams and the reasoning behind every decision, lives at
**[sotto.doyled-it.com](https://sotto.doyled-it.com)** (source in [`docs/`](docs/)).

## Repository layout

```
sotto/
├── app/                  # Android client (Kotlin + Jetpack Compose)
├── sidecar/              # Rust iroh transport sidecar (dial by public key, pairing, trust store)
├── server/
│   ├── orchestrator/     # Python FastAPI: agent loop, tools, voice, memory, sidecar client
│   ├── tts/              # Kokoro-FastAPI
│   ├── stt/              # whisper.cpp server (Parakeet runs native on Mac)
│   └── docker-compose.yml
├── mac-app/              # SwiftUI menu-bar supervisor; bundles native Ollama + Parakeet
├── deploy/
│   └── compose.linux-nvidia.yml   # full in-container GPU
├── automation/           # the autonomous build engine
├── scripts/              # repo tooling (per-file AGPL license headers)
└── docs/                 # the design + docs site (GitHub Pages)
```

Why the split: Docker on macOS cannot access the Apple GPU (a Hypervisor.framework
limitation), so the model engine runs natively and only the non-GPU services are
containerized. A Linux host with an NVIDIA card runs everything in containers.

## Quickstart

To bring up the whole stack from a clean machine, on either a Mac or a Linux host
with an NVIDIA card, follow [`docs/quickstart.md`](docs/quickstart.md). It covers
prerequisites, configuration, pulling the models, both deploy paths, verifying the
server answers, and pairing the phone.

For just the Python orchestrator, the first runnable piece (needs
[uv](https://docs.astral.sh/uv/)):

```bash
cd server/orchestrator
uv sync --extra dev
uv run sotto-orchestrator        # serves on http://127.0.0.1:8000
uv run pytest                    # run the tests
```

See [`server/orchestrator/README.md`](server/orchestrator/README.md) for the API surface.

## Roadmap

The build order always leaves something working. Each phase is a milestone in the
[issue tracker](https://github.com/hey-sotto/sotto/milestones).

| Phase | What ships |
| --- | --- |
| 0 | **Link first.** The iroh transport: phone and Mac dialing each other by public key over a direct encrypted link, with relay fallback, reaching a test service from anywhere. |
| 1 | **Server text loop.** Ollama + Gemma 4 and the orchestrator with an OpenAI-compatible endpoint. |
| 2 | **Chatbot app.** The Compose UI, chats and projects synced to the Mac, text in and out. |
| 3 | **Voice loop.** Parakeet and Kokoro on the Mac; capture and playback in the app. |
| 4 | **Assistant role + tools.** Gesture invocation, the tool registry, and the permissions screen. |
| 5 | **Package and open-source.** Mac app, compose files, quickstarts, pinned versions. |
| 6 | **Global memory.** The memories table, retrieval, and the management UI, scoped per project. |

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md). Branch from `main`, run the gate for the
component you touched, open a PR, and apply one `version:major` / `version:minor` /
`version:patch` label so the version bump and changelog are automatic.

## Security and privacy

This is a privacy-first project. Please report vulnerabilities through
[GitHub private security advisories](https://github.com/hey-sotto/sotto/security/advisories),
not public issues. See [SECURITY.md](SECURITY.md) for the threat model and scope.

## License

sotto is licensed under the [GNU AGPL-3.0-only](LICENSE). Running a modified version as a
network service obligates you to make your source available to its users.
