# Contributing to sotto

Thanks for your interest in contributing. sotto is a fully private, self-hosted
voice assistant and chatbot built from three components: a Python FastAPI server
(the orchestrator and speech services), an Android client in Kotlin and Jetpack
Compose, and a SwiftUI macOS supervisor app. This document covers how to set up a
development environment, the expected code style, and the pull request workflow.

## Project layout

| Path | Component | Toolchain |
| --- | --- | --- |
| `server/orchestrator/` | FastAPI brain, OpenAI-compatible API, chat/project store | Python 3.13+, uv, ruff, pytest |
| `sidecar/` | iroh transport daemon and local socket protocol | Rust, cargo, rustfmt, clippy |
| `server/stt/recognizer/` | Mac recognizer service (Parakeet via sherpa-onnx, loopback) | Python 3.13+, uv, ruff, pytest |
| `server/tts/`, `server/stt/` | Kokoro TTS and whisper.cpp STT services | Docker, upstream projects |
| `app/` | Android client | Kotlin, Gradle, ktlint, detekt |
| `mac-app/` | macOS menu-bar supervisor | Swift, Xcode, swiftformat, swiftlint |
| `docs/` | Design and docs site (GitHub Pages) | static HTML |

Most work today is in `server/orchestrator/`, which is the only component with
runnable code. The `app/` directory now has its Gradle scaffold, and `mac-app/` now
has its Swift package skeleton.

## Getting started

### Prerequisites

- Server: [Python 3.13+](https://www.python.org/) and [uv](https://docs.astral.sh/uv/)
- Android (when working in `app/`): JDK 17+, the Android SDK, the Gradle wrapper
- macOS (when working in `mac-app/`): Xcode and the Swift toolchain
- [pre-commit](https://pre-commit.com/) for the commit hooks

### Setup

```bash
git clone https://github.com/hey-sotto/sotto.git
cd sotto
pre-commit install

# Bring up the orchestrator
cd server/orchestrator
uv sync --extra dev
uv run pytest
```

## Development workflow

1. **Create a branch.** Never commit directly to `main`. Use a descriptive name such as `feat/streaming-completions` or `fix/sync-conflict`.
2. **Make focused changes.** Keep commits small and follow the commit-message conventions below.
3. **Run the gate for the component you touched** before pushing.
4. **Push and open a pull request** against `main`. Fill out the PR template and link related issues (`Closes: #123`).
5. **Apply exactly one `version:*` label** so the release automation picks the right semver bump on merge.

### Component gates

These are the same commands CI runs. Run the one matching what you changed.

```bash
# server/orchestrator
uv run ruff format --check . && uv run ruff check . && uv run pytest

# server/stt/recognizer (the model-backed test skips without the model)
cd server/stt/recognizer && uv sync --extra dev && uv run ruff format --check . && uv run ruff check . && uv run pytest

# sidecar  (Rust)
cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test

# app  (run from app/)
./gradlew ktlintCheck detekt test

# mac-app  (run from mac-app/)
swiftformat --lint . && swiftlint && swift test
```

The orchestrator `pytest` gate deselects live-backend tests by default (`-m 'not gpu'`), so it needs no model or GPU. The `gpu`-marked suite (`uv run pytest -m gpu`) needs a real Ollama with the selected model pulled and runs on the self-hosted Mac runner via the `CI (GPU, self-hosted)` workflow; it is a supplementary signal, not the required cloud gate.

The `integration`-marked suite drives the real `sotto-sidecar` binary bridging a live orchestrator on loopback (the Phase 0 data-plane slice). The default `pytest` run still collects these tests, but their fixture skips at runtime when no binary is built, so the gate stays green without Rust. To run them, build the sidecar first and point the tests at it:

```bash
(cd sidecar && cargo build --bin sotto-sidecar)
cd server/orchestrator
SOTTO_SIDECAR_BIN=$(git rev-parse --show-toplevel)/sidecar/target/debug/sotto-sidecar uv run pytest -m integration
```

CI runs it in the dedicated `Data-plane integration` job, which installs both toolchains.

The transport also has a packaged connectivity gate (transport spec section 9): the
`sotto-sidecar smoke` subcommand spawns real listener, dialer, and intruder sidecar
processes on one host against a loopback test service and asserts the eight steps of
9.1. `cargo test` already runs it in-process via `tests/smoke.rs`; to run it as CI
does, use the script:

```bash
scripts/sidecar-smoke.sh
```

Steps 1 to 5 and 8 are required green. Step 6 (relay fallback) runs only with
`SOTTO_IROH_RELAY_URL` set to a self-hosted relay, and step 7 (direct upgrade) is
`xfail-allowed` unless `SOTTO_SMOKE_REQUIRE_DIRECT=1` (the manual/staging run).

### Commit hooks

The repository uses [pre-commit](https://pre-commit.com/) with the tracked
`.pre-commit-config.yaml`. The ruff hooks are scoped to `server/` (both Python projects), the cargo hooks
to `sidecar/`, and the `license-headers` hook runs `scripts/license_headers.py
--check` over every stamped language so a file missing its AGPL-3.0 header is caught
before the commit rather than after CI. Do not bypass hooks with `--no-verify`. If a
hook fails, fix the underlying issue and commit again. Keep `.pre-commit-config.yaml`,
the CI jobs, and the gate commands above in sync in the same commit when you change
any of them.

## Code style

- **Python:** [ruff](https://docs.astral.sh/ruff/) is the source of truth for both formatting and linting. Target Python 3.13+, use modern typing (`list[T]`, `str | None`, `type` aliases), and Google-style docstrings with an "Arguments:" section. Type hints belong in signatures, not docstrings.
- **Kotlin:** ktlint and detekt, Material 3 theming, unidirectional state (MVI) per the app architecture.
- **Swift:** swiftformat and swiftlint.
- Keep layer boundaries intact. In the orchestrator, the HTTP layer stays thin and the agent loop and store live in their own modules.

## Testing

- Server tests live under `server/orchestrator/tests/` and use httpx `ASGITransport`, so they need no live server or network.
- Prefer real implementations over mocks where practical (for example the in-memory `ChatStore`).
- New features and bug fixes should include tests whenever the code under change is testable.

## Commit messages

Use the [Conventional Commits](https://www.conventionalcommits.org/) format:

```
<type>[optional scope]: <description>

[optional body]

[optional footer(s)]
```

Common types: `feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `chore`, `ci`, `build`.
Breaking changes use `!` after the type (`feat!: change the sync protocol`) or a
`BREAKING CHANGE:` footer. Examples:

```
feat(orchestrator): stream chat completions over SSE
fix(app): cancel the turn scope on barge-in
docs(security): document the transport threat model
```

## Pull requests

- Keep PRs focused on a single concern when possible.
- Fill in the PR template: summary, testing notes, screenshots for UI changes.
- CI must be green before a maintainer reviews.
- A maintainer merges via the GitHub UI once approved.
- **Update the nearest `CLAUDE.md`.** Every PR touches the `CLAUDE.md` closest to the code it changes (the root file, or a component guide such as `app/CLAUDE.md`) so the status, open gaps, conventions and gotchas stay current. Replace stale lines rather than appending, and record current behavior, not history. The `CLAUDE.md updated` check (`.github/workflows/claude-md-check.yml`) fails a PR that touches no `CLAUDE.md`, and fails any PR that leaves the root over 300 lines or a component guide over 400. If the change genuinely has nothing to record, say so in the PR description and add `[skip claude-md]` to the PR title or body (the size caps still apply).

### Version labels

On merge, the `Version Bump` workflow reads PR labels to decide the next semver
bump, updates the top-level `VERSION` file and `CHANGELOG.md`, and tags the release.
Apply exactly **one** of:

| Label | Bump | When to use |
| --- | --- | --- |
| `version:major` | MAJOR | Breaking changes to the API, sync protocol, stored data, or config schema |
| `version:minor` | MINOR | New features, new endpoints, new screens |
| `version:patch` | PATCH | Bug fixes, docs, refactors, CI/build-only changes |

If no `version:*` label is present, no bump is cut. Use that for purely internal
changes that should land but not ship. Do not edit `VERSION` by hand; the workflow
owns it.

## Reporting bugs and requesting features

Use the issue templates in [`.github/ISSUE_TEMPLATE`](.github/ISSUE_TEMPLATE). For
security or privacy issues, see [SECURITY.md](SECURITY.md). Do not open a public
issue for those.

## License

By contributing, you agree that your contributions will be licensed under the
[GNU AGPL-3.0-only](LICENSE).

Every first-party source file carries a two-line SPDX header
(`SPDX-License-Identifier: AGPL-3.0-only`) so the license travels with the
file. When you add a new `.py`, `.rs`, `.kt`, `.kts`, `.swift`, or `.sh` file,
stamp it with:

```bash
python scripts/license_headers.py --apply   # add the header where missing
python scripts/license_headers.py --check   # verify (the Python gate runs this)
```

The tool is idempotent and preserves shebangs and the `Package.swift`
tools-version directive. Coverage is enforced two ways: the `license-headers`
pre-commit hook runs the `--check` before each commit, and
`test_license_headers.py` re-runs it in the required Python gate.
