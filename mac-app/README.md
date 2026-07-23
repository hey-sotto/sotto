# SOTTO macOS supervisor

A SwiftUI menu-bar app that makes the Mac mini a one-click appliance. It launches and
supervises the required fleet (the native model engine Ollama on Metal, the
orchestrator, and the iroh transport sidecar), with the Mac speech services (Kokoro,
whisper) as opt-in extras. One `.dmg`, open, done. This is the best-experience path on
Apple Silicon.

This directory now holds the buildable Swift package skeleton. The supervisor and
voice features grow inside it; the full appliance experience is roadmap Phase 5.

## Package layout

A single SwiftPM package (`SottoMacApp`) with one app executable, three libraries, a
packaging helper executable, and their test targets:

- `SottoMenuBar` (executable): the SwiftUI app shell. A regular Dock app with the
  three-column workspace window plus a `MenuBarExtra` companion over the supervised
  services.
- `TransportClient` (library): a placeholder control client for the iroh sidecar's
  local socket. It carries the socket path and protocol constants from
  [`../docs/specs/transport.md`](../docs/specs/transport.md); the socket I/O lands
  with the sidecar wiring.
- `Supervisor` (library): the process manager for the Mac's native services (Ollama,
  Parakeet, Kokoro, the orchestrator, the sidecar). Each service carries a real
  readiness check rather than bare liveness (an HTTP endpoint, or the sidecar's
  control-socket `status`), and each running process is sampled for CPU, resident
  memory, and uptime through `proc_pid_rusage`, alongside the restart count the
  supervisor already tracked.
- `Packaging` (library): the app-bundle manifest and the app icon. `SottoIdentity`
  single-sources the bundle identity (bundle id, names, icon name, menu-bar-agent flag,
  macOS floor) that the distributable `.app` carries, and `BundleManifest` renders it to
  an `Info.plist`, so the identity, the copied binary name, and `CFBundleExecutable`
  cannot drift. `AppIcon.swift` draws the icon (see "App icon" below).
- `sotto-package` (executable): a build-time CLI that renders the `Info.plist` and the
  `.iconset`, and reports the bundle, executable, and icon names for the packaging
  script. It is not shipped inside the app.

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

## Packaging a distributable bundle

`scripts/package.sh` (or `make package`) turns a release build into a distributable
`.app` and `.dmg` under `dist/` (git-ignored):

```bash
cd mac-app
make package
# -> dist/Sotto.app          the menu-bar app bundle
# -> dist/Sotto-<version>.dmg a compressed disk image of it
```

The script builds `--configuration release`, assembles `Sotto.app/Contents` around the
`SottoMenuBar` binary with an `Info.plist` rendered from the `Packaging` library, renders
the app icon into `Contents/Resources/Sotto.icns`, stages the native service helpers the
supervisor launches into `Contents/MacOS`, signs the staged helpers bottom-up and then the
bundle (so a nested helper does not invalidate the signature), and wraps it in a `UDZO`
`.dmg`. The version comes from the top-level [`../VERSION`](../VERSION).

### App icon

The icon is generated from source, not committed as binary exports. `AppIcon.swift` in
the `Packaging` library defines the artwork as fractions of the canvas: the five-bar Sotto
waveform mark (the same signature the menu-bar `WaveformGlyph` draws, frozen at rest) in
amber on a near-black rounded tile, matching the palette in
[`../CLAUDE.md`](../CLAUDE.md). `package.sh` renders it to every macOS slot:

```bash
swift run sotto-package iconset --output dist/Sotto.iconset
iconutil --convert icns dist/Sotto.iconset --output Sotto.icns
```

One definition covers 16pt through 512pt at 1x and 2x, so no slot can drift from the
others, and a palette change is a one-line edit rather than ten re-exported PNGs.
`CFBundleIconFile` names the resulting `Sotto` resource. There is no asset catalog: a
SwiftPM build has no `actool` step, so an `.icns` is the portable form here.

### Bundled native service helpers

The supervisor resolves each service executable inside the bundle first
(`Contents/MacOS`), then the standard package-manager and system locations, never
`PATH`. `package.sh` stages the helpers it can build reproducibly:

- the Rust iroh sidecar (`sotto-sidecar`), built from [`../sidecar`](../sidecar).
- the orchestrator (`sotto-orchestrator`), copied from `SOTTO_ORCHESTRATOR_BIN` when set
  (a self-contained build produced separately).

Ollama is not vendored (it is a large, separately-pinned third-party binary the runner
resolves from `/opt/homebrew/bin`, `/usr/local/bin`, or an install path an installer
provisions). The required fleet is the orchestrator, the sidecar, and Ollama. The Mac
speech services (Kokoro, whisper) are optional (on-device STT/TTS is canonical), are not
launched by default, and their absence is not an unhealthy state.

### Signing and notarization (manual, credentialed)

Ad-hoc signing is enough to run the app on the machine that built it, but Gatekeeper
blocks an ad-hoc bundle downloaded from elsewhere. Distributing to other Macs needs a
Developer ID signature and Apple notarization, which require an Apple Developer account
and secrets, so the automated build does not perform them. To release a signed build:

```bash
# 1. Sign with a Developer ID Application identity (hardened runtime).
SOTTO_CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" ./scripts/package.sh

# 2. Notarize the .dmg with your stored credentials, then staple the ticket.
xcrun notarytool submit dist/Sotto-<version>.dmg --keychain-profile sotto-notary --wait
xcrun stapler staple dist/Sotto-<version>.dmg
```

## Why a native supervisor, not just Docker

Docker on macOS cannot access the Apple GPU (a Hypervisor.framework limitation), so
a model inside a Mac container falls back to CPU and runs several times slower. The
resolution: run the model engine natively and supervise it from this app. The Docker
Compose path in [`../server/`](../server/) is for Linux hosts and the portable
reference build.

## Responsibilities (planned)

- Version-pin and provision native Ollama (resolved from its install path, not vendored).
- Start, stop, restart, and health-check the native services and the containers.
- Surface status in the menu bar and a simple settings window.
- Keep the tunnel client connected.

See [`../CLAUDE.md`](../CLAUDE.md) and https://sotto.doyled-it.com for the full design.
