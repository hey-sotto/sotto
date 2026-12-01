#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

# Promote a completed milestone: open the milestone/phase-N -> main pull request
# that carries the Closes #N list for every issue the phase finishes.
#
# The engine merges each feat PR into a stacked milestone/phase-N branch, never
# into main. A milestone branch is not the default branch, so a feat PR's
# "Closes #N" does nothing and the issue stays open with status:done. Those
# issues close only when this promotion PR merges, which is also the single
# human review point for a phase (automation/README.md).
#
# A milestone is complete when every one of its open issues is either
# status:done or an epic whose sub-issues are all finished. Anything else (ready,
# in-progress, needs-human) blocks promotion and is listed.
#
# Usage:
#   bash automation/promote_milestone.sh 7              # check, then open the PR
#   bash automation/promote_milestone.sh 7 --dry-run    # check and print, change nothing
#   bash automation/promote_milestone.sh 7 --auto       # open the PR and enable auto-merge
#   bash automation/promote_milestone.sh 5 --force      # promote despite a needs-human tail
#   bash automation/promote_milestone.sh --all          # report every milestone's readiness
#
# Merging stays a human action by default: the PR is opened, assigned, and
# labeled, and the URL is printed. --auto hands the merge to GitHub once the
# required checks pass.

set -uo pipefail

REPO="${SOTTO_REPO:-hey-sotto/sotto}"
ASSIGNEE="${SOTTO_ASSIGNEE:-doyled-it}"

die() { printf 'promote: %s\n' "$*" >&2; exit 1; }
log() { printf '  %s\n' "$*"; }

command -v gh >/dev/null 2>&1 || die "gh is not installed"
command -v jq >/dev/null 2>&1 || die "jq is not installed"
gh auth status >/dev/null 2>&1 || die "gh is not authenticated (run: gh auth login)"

phase=""
dry=0
auto=0
all=0
force=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry=1 ;;
    --auto) auto=1 ;;
    --all) all=1 ;;
    --force) force=1 ;;
    [0-9]*) phase="$arg" ;;
    *) die "unknown argument: $arg" ;;
  esac
done
[ "$all" -eq 0 ] && [ -z "$phase" ] && die "usage: promote_milestone.sh <phase-number> [--dry-run] [--auto] | --all"

milestones="$(gh api "repos/$REPO/milestones?state=all&per_page=100" 2>/dev/null)" \
  || die "could not read milestones from $REPO"

# --- readiness ---------------------------------------------------------------
# Echoes one line per open issue that blocks promotion: "<number> <status> <title>".
blockers_for() {
  local title="$1" issues
  issues="$(gh issue list --repo "$REPO" --state open --milestone "$title" \
              --limit 200 --json number,title,labels 2>/dev/null)" || return 1
  # An epic is a tracking issue, not work: it blocks only while its sub-issues
  # are unfinished, and is reported separately so a human closes it after the
  # promotion lands.
  local epics
  epics="$(printf '%s' "$issues" | jq -r '.[] | select([.labels[].name]|index("epic")) | .number')"
  local pending_epics=""
  for n in $epics; do
    local sum
    sum="$(gh api "repos/$REPO/issues/$n" --jq \
      '"\(.sub_issues_summary.completed // 0) \(.sub_issues_summary.total // 0)"' 2>/dev/null)"
    local done_n="${sum%% *}" total_n="${sum##* }"
    if [ "${total_n:-0}" -eq 0 ] || [ "${done_n:-0}" -lt "${total_n:-0}" ]; then
      pending_epics="$pending_epics $n"
    fi
  done
  printf '%s' "$issues" | jq -r --arg pending "$pending_epics" '
    ($pending | split(" ") | map(select(. != "") | tonumber)) as $pe |
    .[] | .number as $num | [.labels[].name] as $n |
    if ($n | index("epic")) then
      (if ($pe | index($num)) then "\(.number)\tepic (sub-issues open)\t\(.title)" else empty end)
    elif ($n | index("status:done")) then empty
    else
      "\(.number)\t\(([$n[] | select(startswith("status:"))] | first) // "no status")\t\(.title)"
    end'
}

report_one() {
  local title="$1" num="$2" branch
  branch="milestone/phase-$num"
  local open closed
  open="$(printf '%s' "$milestones" | jq -r --arg t "$title" '.[]|select(.title==$t)|.open_issues')"
  closed="$(printf '%s' "$milestones" | jq -r --arg t "$title" '.[]|select(.title==$t)|.closed_issues')"
  local blockers ahead="n/a"
  blockers="$(blockers_for "$title")"
  if git ls-remote --exit-code --heads origin "$branch" >/dev/null 2>&1; then
    git fetch origin -q "$branch" main >/dev/null 2>&1 || true
    ahead="$(git rev-list --count "origin/main..origin/$branch" 2>/dev/null || echo '?')"
  else
    ahead="no branch"
  fi
  if [ -z "$blockers" ]; then
    printf '  %-46s closed=%-3s open=%-3s ahead=%-8s READY\n' "$title" "$closed" "$open" "$ahead"
  else
    printf '  %-46s closed=%-3s open=%-3s ahead=%-8s blocked by %s\n' \
      "$title" "$closed" "$open" "$ahead" "$(printf '%s\n' "$blockers" | grep -c .)"
  fi
}

if [ "$all" -eq 1 ]; then
  echo "Milestone promotion readiness ($REPO)"
  while IFS=$'\t' read -r t n; do
    [ -n "$n" ] && report_one "$t" "$n"
  done < <(printf '%s' "$milestones" | jq -r '.[] | select(.state=="open") |
    "\(.title)\t\(.title | capture("^Phase (?<n>[0-9]+)").n // "")"' | sort -t$'\t' -k2 -n)
  exit 0
fi

title="$(printf '%s' "$milestones" | jq -r --arg p "Phase $phase:" '.[]|select(.title|startswith($p))|.title' | head -1)"
[ -z "$title" ] && die "no milestone titled 'Phase $phase: ...' in $REPO"
branch="milestone/phase-$phase"

echo "Promoting: $title"
echo "Branch:    $branch -> main"

blockers="$(blockers_for "$title")"

# A promoted phase has its branch deleted, so a missing branch with no blockers
# means the work is already on main and only the milestone itself is still open.
if ! git ls-remote --exit-code --heads origin "$branch" >/dev/null 2>&1; then
  echo ""
  if [ -z "$blockers" ]; then
    log "$branch does not exist: this phase is already promoted."
    log "Close the milestone to match: gh api -X PATCH repos/$REPO/milestones/N -f state=closed"
    exit 0
  fi
  die "$branch does not exist on origin, and the milestone still has open work"
fi
git fetch origin -q "$branch" main >/dev/null 2>&1 || true
if [ -n "$blockers" ]; then
  echo ""
  if [ "$force" -eq 1 ]; then
    echo "  INCOMPLETE, promoting anyway (--force). The Closes list covers only the"
    echo "  finished issues, so these stay open after the merge:"
  else
    echo "  NOT COMPLETE. These open issues are neither status:done nor a finished epic:"
  fi
  printf '%s\n' "$blockers" | while IFS=$'\t' read -r n st ti; do
    printf '    #%-5s %-24s %s\n' "$n" "$st" "$ti"
  done
  echo ""
  if [ "$force" -eq 0 ]; then
    echo "  Promotion is for a complete milestone. Finish or re-milestone these first,"
    echo "  or pass --force to promote the branch as it stands."
    exit 1
  fi
fi

ahead="$(git rev-list --count "origin/main..origin/$branch" 2>/dev/null || echo 0)"
if [ "$ahead" -eq 0 ]; then
  echo ""
  log "$branch carries no commits that are not already on main."
  log "Nothing to promote. If its issues are still open, close them by hand or"
  log "delete the stale branch: git push origin --delete $branch"
  exit 0
fi

# The promotion closes the finished work only: every open issue in the milestone
# except the blockers (empty unless --force was used). Ordered low to high so the
# body reads like the phase plan.
skip="$(printf '%s\n' "$blockers" | cut -f1 | tr '\n' ' ')"
milestone_issues="$(gh issue list --repo "$REPO" --state open --milestone "$title" \
  --limit 200 --json number,title)"
closes="$(printf '%s' "$milestone_issues" | jq -r --arg skip "$skip" \
  '($skip | split(" ") | map(select(. != "") | tonumber)) as $s |
   sort_by(.number)[] | .number as $num | select(($s | index($num)) | not) | "Closes #\($num)"')"
titles="$(printf '%s' "$milestone_issues" | jq -r --arg skip "$skip" \
  '($skip | split(" ") | map(select(. != "") | tonumber)) as $s |
   sort_by(.number)[] | .number as $num | select(($s | index($num)) | not) | "- #\($num) \(.title)"')"
[ -z "$closes" ] && die "no finished issues to close; nothing to promote"

echo ""
[ "$force" -eq 0 ] && log "complete: every open issue is status:done or a finished epic"
log "$ahead commits ahead of main"
echo ""

body_file="$(mktemp -t sotto-promote)"
{
  if [ "$force" -eq 1 ]; then
    printf 'Promotes the **%s** integration branch to `main` (partial: the milestone\n' "$title"
    printf 'still has open work, listed below).\n\n'
  else
    printf 'Promotes the completed **%s** integration branch to `main`.\n\n' "$title"
  fi
  printf 'The issues below are finished and merged into `%s`; they stay open only\n' "$branch"
  printf 'because a feat PR merging into a non-default branch cannot close them. This PR\n'
  printf 'carries the `Closes` list, so merging it closes them.\n\n'
  printf '## What lands\n\n%s commits across %s issues:\n\n%s\n\n' "$ahead" "$(printf '%s\n' "$titles" | grep -c .)" "$titles"
  printf '## Review\n\nThis is the human review point for the phase: one diff, `git diff main...%s`.\n\n' "$branch"
  printf '%s\n' "$closes"
} > "$body_file"

if [ "$dry" -eq 1 ]; then
  echo "--- PR body (dry run, nothing created) ---"
  cat "$body_file"
  rm -f "$body_file"
  exit 0
fi

existing="$(gh pr list --repo "$REPO" --state open --base main --head "$branch" --json url --jq '.[0].url // ""')"
if [ -n "$existing" ]; then
  log "a promotion PR is already open:"
  echo ""
  echo "$existing"
  rm -f "$body_file"
  exit 0
fi

url="$(gh pr create --repo "$REPO" --base main --head "$branch" \
  --title "$title: promote to main" \
  --body-file "$body_file" \
  --assignee "$ASSIGNEE" 2>&1 | tail -1)"
rm -f "$body_file"
case "$url" in
  https://*) ;;
  *) die "gh pr create failed: $url" ;;
esac

# Labels are applied after creation so a missing label never blocks the PR.
gh pr edit "$url" --add-label "enhancement" >/dev/null 2>&1 \
  || log "note: could not apply the enhancement label; add one by hand"

if [ "$auto" -eq 1 ]; then
  if gh pr merge "$url" --auto --merge >/dev/null 2>&1; then
    log "auto-merge enabled: lands when the required checks pass"
  else
    log "note: could not enable auto-merge; merge it by hand once green"
  fi
fi

echo ""
echo "$url"
