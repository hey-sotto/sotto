# AGENTS.md

The canonical guide for working in this repository is [`CLAUDE.md`](CLAUDE.md). It
covers the architecture, the build and test gates per component, code style,
versioning, and the project-specific gotchas. Read it first.

## Required local gates

Run the gate for the component you changed before opening a PR. These match CI.

```bash
# server/orchestrator
cd server/orchestrator && uv sync --extra dev
uv run ruff format --check . && uv run ruff check . && uv run pytest

# app  (once the Gradle project exists)
./gradlew ktlintCheck detekt test

# mac-app  (once the Swift package exists)
swiftformat --lint . && swiftlint && swift test
```

## Quick reminders

- Never commit to `main`; branch as `feat/...` or `fix/...`.
- Conventional Commits. No em dashes in any prose, comments, or commit messages.
- The version lives only in `VERSION` and is bumped by the `Version Bump` workflow from the PR's `version:*` label. Do not edit it by hand.
- Name components by their local role; do not prefix package or directory names with `sotto`.
