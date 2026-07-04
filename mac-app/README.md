# SOTTO macOS supervisor

A SwiftUI menu-bar app that makes the Mac mini a one-click appliance. It bundles and
launches the native model engine (Ollama on Metal) and native Parakeet (Neural
Engine), and runs Kokoro, the orchestrator, and the tunnel client alongside. One
`.dmg`, open, done. This is the best-experience path on Apple Silicon.

This directory now holds the buildable Swift package skeleton. The supervisor and
voice features grow inside it; the full appliance experience is roadmap Phase 5.

## Package layout

A single SwiftPM package (`SottoMacApp`) with three targets and two test targets:

- `SottoMenuBar` (executable): the SwiftUI `MenuBarExtra` app shell. No dock icon, no
  main window; it renders a placeholder status menu over the supervised services.
- `TransportClient` (library): a placeholder control client for the iroh sidecar's
  local socket. It carries the socket path and protocol constants from
  [`../docs/specs/transport.md`](../docs/specs/transport.md); the socket I/O lands
  with the sidecar wiring.
- `Supervisor` (library): a placeholder manager for the Mac's native services
  (Ollama, Parakeet, Kokoro, the orchestrator, the sidecar).

## Build settings

- Swift tools version: `5.9` (declared in `Package.swift`).
- Minimum deployment target: macOS 14 (Sonoma). `MenuBarExtra` needs macOS 13+; 14 is
  the floor this package builds and tests against.
- App bundle identifier: `com.doyled-it.sotto.macapp` (used when the executable is
  wrapped in an app bundle for distribution; the SwiftPM build itself needs no bundle).

## Build and test

```bash
cd mac-app
swift build
swiftformat --lint . && swiftlint && swift test
```

CI runs this gate on a macOS runner (see `../.github/workflows/ci.yml`).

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
