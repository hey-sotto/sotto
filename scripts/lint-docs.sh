#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

# Doc-lint gate for SOTTO's prose docs.
#
# This is the CI checker for issue #17: it asserts that the networking guidance
# in docs/networking.md exists, carries the required headings and phrasing, uses
# no em dashes, does not reintroduce a mandatory-VPN or Tailscale dependency
# outside the clearly fenced historical note, and is reachable from the
# published design page. It is pure text inspection over docs/ so it needs no
# toolchain beyond a POSIX shell and grep.
#
# Run from the repository root: scripts/lint-docs.sh
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

networking="docs/networking.md"
index="docs/index.html"
fail=0

fail_msg() {
  printf 'doc-lint: FAIL: %s\n' "$1" >&2
  fail=1
}

# 1. The doc must exist.
if [[ ! -f "$networking" ]]; then
  fail_msg "$networking is missing"
  # Nothing else to check without the file.
  exit 1
fi

# 2. Required section headings (exact heading text, any markdown heading level).
required_headings=(
  "Do I need a VPN?"
  "Running a commercial VPN alongside SOTTO"
  "Split-tunnel the SOTTO app on Android"
)
for heading in "${required_headings[@]}"; do
  if ! grep -qE "^#+[[:space:]]+${heading//\?/\\?}[[:space:]]*$" "$networking"; then
    fail_msg "$networking is missing the heading: $heading"
  fi
done

# 3. Required plain-language phrasing.
if ! grep -qF "no VPN is required" "$networking"; then
  fail_msg "$networking must contain the phrase \"no VPN is required\""
fi

# 4a. No em dashes (U+2014) anywhere in the doc. Match the literal UTF-8 bytes
# (E2 80 94) so the check is portable across GNU and BSD grep rather than relying
# on a -P Unicode escape that BSD grep silently ignores.
em_dash=$'\xe2\x80\x94'
if grep -qF "$em_dash" "$networking"; then
  fail_msg "$networking contains an em dash (U+2014); use a period, comma, or parentheses"
fi

# 4b. No policy-reversing VPN/Tailscale dependency language outside the fenced
# historical note. The note is delimited by HTML comment markers so the checker
# can strip it before scanning; those markers let the doc explain the dropped
# coupling without tripping the token check.
#
# Guard the fence itself first: exactly one start and one end marker, start
# before end. Without this, a deleted or malformed end marker would leave the
# whole tail of the doc exempted and let a policy-reversing edit slip through.
note_start="$(grep -n '<!-- historical-note:start -->' "$networking" | head -1 | cut -d: -f1 || true)"
note_end="$(grep -n '<!-- historical-note:end -->' "$networking" | head -1 | cut -d: -f1 || true)"
start_count="$(grep -c '<!-- historical-note:start -->' "$networking" || true)"
end_count="$(grep -c '<!-- historical-note:end -->' "$networking" || true)"
if [[ "$start_count" -ne 1 || "$end_count" -ne 1 || "${note_start:-0}" -ge "${note_end:-0}" ]]; then
  fail_msg "$networking historical-note fence is malformed (need one start marker before one end marker)"
fi
body_without_note="$(
  awk '
    /<!-- historical-note:start -->/ { skip = 1; next }
    /<!-- historical-note:end -->/   { skip = 0; next }
    skip != 1 { print }
  ' "$networking"
)"
forbidden_tokens=(
  "Tailscale"
  "mandatory"
  "required VPN"
)
for token in "${forbidden_tokens[@]}"; do
  if printf '%s\n' "$body_without_note" | grep -qF "$token"; then
    fail_msg "$networking uses policy-reversing token \"$token\" outside the fenced historical note"
  fi
done

# 5. The published design page must link to the doc.
if [[ ! -f "$index" ]]; then
  fail_msg "$index is missing"
elif ! grep -qE 'href="[^"]*networking\.md"' "$index"; then
  fail_msg "$index must link to networking.md (an href to networking.md)"
fi

if [[ "$fail" -ne 0 ]]; then
  printf 'doc-lint: one or more checks failed\n' >&2
  exit 1
fi

printf 'doc-lint: all checks passed\n'
