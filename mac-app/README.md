# SOTTO macOS supervisor

A SwiftUI menu-bar app that makes the Mac mini a one-click appliance. It bundles and
launches the native model engine (Ollama on Metal) and native Parakeet (Neural
Engine), and runs Kokoro, the orchestrator, and the tunnel client alongside. One
`.dmg`, open, done. This is the best-experience path on Apple Silicon.

This directory holds the plan until the Swift package lands (roadmap Phase 5).

## Why a native supervisor, not just Docker

Docker on macOS cannot access the Apple GPU (a Hypervisor.framework limitation), so
a model inside a Mac container falls back to CPU and runs several times slower. The
resolution: run the model engine natively and supervise it from this app. The Docker
Compose path in [`../server/`](../server/) is for Linux hosts and the portable
reference build.

## Responsibilities (planned)

- Bundle and version-pin native Ollama and Parakeet.
- Start, stop, restart, and health-check the native services and the containers.
- Surface status in the menu bar and a simple settings window.
- Keep the tunnel client connected.

See [`../CLAUDE.md`](../CLAUDE.md) and https://sotto.doyled-it.com for the full design.
