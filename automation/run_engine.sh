#!/usr/bin/env bash
#
# Local driver for the SOTTO autonomous engine. Headless Claude does the creative
# work for ONE issue (code, tests, review, commit) and writes a handoff file; then
# THIS script does the mechanical git and GitHub steps (push, PR, CI wait, merge,
# relabel, decision log) in plain bash, where no Claude permission layer applies.
# That is why unattended pushes work regardless of permission settings.
#
# Requirements: claude (authenticated), gh (push + PR + issue write), uv, python3, jq.
# All real state lives in GitHub and git, so a run interrupted by a usage limit
# resumes on the next invocation.

set -uo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:$PATH"

REPO="doyled-it/sotto"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="$SCRIPT_DIR/.engine-logs"
LOCKDIR="$SCRIPT_DIR/.engine.lock.d"
PROMPT_FILE="$SCRIPT_DIR/engine-prompt.txt"
HANDOFF="$REPO_DIR/.git/engine-handoff.json"
MODEL="${SOTTO_ENGINE_MODEL:-opus}"
CI_MAX_POLLS="${SOTTO_CI_MAX_POLLS:-40}"   # ~10 min at 15s

mkdir -p "$LOG_DIR"
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "$(date -u +%FT%TZ) another engine run is in progress; skipping" >> "$LOG_DIR/skips.log"
  exit 0
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null || true' EXIT

cd "$REPO_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$LOG_DIR/run-$STAMP.log"

log() { echo "$(date -u +%FT%TZ) $*"; }

{
  echo "=== SOTTO engine run $STAMP (model: $MODEL) ==="
  rm -f "$HANDOFF"

  # Self-heal from any prior interrupted run BEFORE doing anything else:
  # return to a clean main (a crashed run can leave tracked edits that would
  # otherwise make every future checkout abort), and release stale claims
  # (status:in-progress issues with no open PR) so abandoned work is retried.
  git checkout main >/dev/null 2>&1 || true
  git fetch origin -q >/dev/null 2>&1 || true
  git reset --hard origin/main >/dev/null 2>&1 || true
  echo "recovery: $(python3 automation/next_issue.py --recover 2>/dev/null | tr -d '\n')"

  # Kill switch; do not spend a Claude call when paused or idle.
  STATE="$(python3 automation/next_issue.py || echo '{}')"
  echo "selector: $STATE"
  case "$STATE" in
    *'"paused": true'* | *'"next": null'*)
      echo "kill switch on or nothing ready; no Claude call this run."
      exit 0
      ;;
  esac

  # Creative phase: Claude implements one issue and writes the handoff file.
  claude -p "$(cat "$PROMPT_FILE")" --model "$MODEL" --dangerously-skip-permissions || true

  if [ ! -f "$HANDOFF" ]; then
    log "no handoff file written; nothing to ship (see Claude output above)."
    exit 0
  fi

  STATUS="$(jq -r '.status // "unknown"' "$HANDOFF")"
  if [ "$STATUS" != "ready-to-ship" ]; then
    log "handoff status='$STATUS'; no shipping step. $(jq -c . "$HANDOFF")"
    exit 0
  fi

  ISSUE="$(jq -r '.issue' "$HANDOFF")"
  BRANCH="$(jq -r '.branch' "$HANDOFF")"
  BASE="$(jq -r '.base' "$HANDOFF")"
  PR_TITLE="$(jq -r '.pr_title' "$HANDOFF")"
  PR_BODY_FILE="$(jq -r '.pr_body_file' "$HANDOFF")"
  DECISION="$(jq -r '.decision_note // ""' "$HANDOFF")"
  # Portable array fill (no mapfile; macOS /bin/bash is 3.2).
  LABELS=()
  while IFS= read -r l; do [ -n "$l" ] && LABELS+=("$l"); done < <(jq -r '.labels[]?' "$HANDOFF")

  log "shipping issue #$ISSUE on $BRANCH -> $BASE"

  # 1. push (plain bash; uses local git credentials, no Claude permission layer)
  if ! git push -u origin "$BRANCH"; then
    log "FAIL: git push $BRANCH. Branch is committed locally; left for a human."
    exit 1
  fi

  # 2. open the PR into the integration branch
  LABEL_ARGS=(); for l in "${LABELS[@]}"; do LABEL_ARGS+=(--label "$l"); done
  PR_URL="$(gh pr create --repo "$REPO" --base "$BASE" --head "$BRANCH" \
            --title "$PR_TITLE" --body-file "$PR_BODY_FILE" 2>&1)" || {
    log "FAIL: gh pr create -> $PR_URL"; exit 1; }
  log "opened $PR_URL"
  gh pr edit "$PR_URL" --repo "$REPO" --add-assignee doyled-it "${LABEL_ARGS[@]}" >/dev/null 2>&1 || true

  # 3. wait for CI
  ci="pending"
  for _ in $(seq 1 "$CI_MAX_POLLS"); do
    out="$(gh pr checks "$PR_URL" --repo "$REPO" 2>&1 || true)"
    if echo "$out" | grep -qiw fail; then ci="fail"; break; fi
    if echo "$out" | grep -qiw pending || echo "$out" | grep -qi "no checks"; then sleep 15; continue; fi
    if echo "$out" | grep -qiw pass; then ci="pass"; break; fi
    sleep 15
  done
  log "CI: $ci"
  if [ "$ci" != "pass" ]; then
    gh pr comment "$PR_URL" --repo "$REPO" --body "Autonomous engine: CI did not reach pass ($ci). Left open for review." >/dev/null 2>&1 || true
    log "not merging (CI=$ci). PR left open: $PR_URL"
    exit 1
  fi

  # 4. auto-merge into the integration branch (never main)
  if ! gh pr merge "$PR_URL" --repo "$REPO" --squash --delete-branch; then
    log "FAIL: gh pr merge $PR_URL"; exit 1; fi
  log "merged $PR_URL into $BASE"

  # 5. close out: relabel done, decision log, unblock dependents
  gh issue edit "$ISSUE" --repo "$REPO" --remove-label status:in-progress --add-label status:done >/dev/null 2>&1 || true
  if [ -n "$DECISION" ]; then
    DLOG="$(gh issue list --repo "$REPO" --search 'Decision Log in:title' --state open --json number -q '.[0].number' 2>/dev/null)"
    [ -n "$DLOG" ] && gh issue comment "$DLOG" --repo "$REPO" \
      --body "Issue #$ISSUE ($PR_URL): $DECISION" >/dev/null 2>&1 || true
  fi
  git checkout main >/dev/null 2>&1 && git pull --ff-only origin main >/dev/null 2>&1 || true
  python3 automation/next_issue.py --sync-labels >/dev/null 2>&1 || true
  git branch -D "$BRANCH" >/dev/null 2>&1 || true
  rm -f "$HANDOFF"
  log "done: #$ISSUE shipped via $PR_URL"
} >> "$LOG" 2>&1

echo "$(date -u +%FT%TZ) run complete -> $LOG" >> "$LOG_DIR/runs.log"
tail -n 1 "$LOG_DIR/runs.log"
