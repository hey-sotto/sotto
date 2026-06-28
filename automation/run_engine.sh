#!/usr/bin/env bash
#
# Local driver for the SOTTO autonomous engine. Runs ONE issue per invocation by
# launching headless Claude Code with the engine prompt. Designed to be fired by
# launchd on an interval (see automation/launchd/), but you can also run it by
# hand. All real state lives in GitHub and git, so a run interrupted by a usage
# limit simply resumes on the next invocation.
#
# Requirements on this machine:
#   - claude (Claude Code CLI) on PATH and authenticated
#   - gh authenticated with push + PR + issue write access to the repo
#   - uv, python3
#
# IMPORTANT: this uses --dangerously-skip-permissions so the run never blocks on a
# prompt. That is the whole point of an unattended runner, but it means the engine
# can run any tool without asking. The safety rails are behavioral and live in
# automation/playbook.md (never push or merge to main, stop on the always-stop
# list). Only run this against this repository.

set -euo pipefail

# launchd starts with a minimal PATH; make sure the toolchain resolves.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="$SCRIPT_DIR/.engine-logs"
LOCKDIR="$SCRIPT_DIR/.engine.lock.d"
PROMPT_FILE="$SCRIPT_DIR/engine-prompt.txt"
MODEL="${SOTTO_ENGINE_MODEL:-opus}"

mkdir -p "$LOG_DIR"

# Single-flight lock (portable, atomic): a long issue can outlast the interval.
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "$(date -u +%FT%TZ) another engine run is in progress; skipping" >> "$LOG_DIR/skips.log"
  exit 0
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null || true' EXIT

cd "$REPO_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$LOG_DIR/run-$STAMP.log"

{
  echo "=== SOTTO engine run $STAMP (model: $MODEL) ==="
  # Respect the kill switch before spending a Claude call.
  STATE="$(python3 automation/next_issue.py || echo '{}')"
  echo "selector: $STATE"
  case "$STATE" in
    *'"paused": true'* | *'"next": null'*)
      echo "kill switch on or nothing ready; no Claude call this run."
      exit 0
      ;;
  esac

  claude -p "$(cat "$PROMPT_FILE")" \
    --model "$MODEL" \
    --dangerously-skip-permissions
} >> "$LOG" 2>&1

echo "$(date -u +%FT%TZ) run complete -> $LOG" >> "$LOG_DIR/runs.log"
