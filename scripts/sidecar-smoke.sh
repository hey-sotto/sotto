#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

# The connectivity smoke gate for the iroh transport (transport spec section 9).
#
# Builds sotto-sidecar and runs its packaged `smoke` subcommand, which spawns
# real listener, dialer, and intruder sidecar processes on one host, bridges the
# listener to a loopback test service, and asserts the eight steps of 9.1. Steps
# 1 to 5 and 8 are deterministic and required green; step 6 (relay fallback) runs
# only when a relay URL is supplied, and step 7 (direct upgrade) is xfail-allowed
# unless SOTTO_SMOKE_REQUIRE_DIRECT is set (transport spec 9.2).
#
# Run from anywhere: scripts/sidecar-smoke.sh
#
# Environment:
#   SOTTO_IROH_RELAY_URL        self-hosted relay URL; enables step 6
#   SOTTO_SMOKE_REQUIRE_DIRECT  set to 1 to make step 7 required (staging/manual)
#   SOTTO_SMOKE_JSON            set to 1 to emit the JSON report instead of text
#   CARGO                       cargo binary to use (default: cargo)
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root/sidecar"

cargo_bin="${CARGO:-cargo}"
"$cargo_bin" build --bin sotto-sidecar

binary="$repo_root/sidecar/target/debug/sotto-sidecar"
if [ ! -x "$binary" ]; then
  echo "sotto-sidecar was not built at $binary" >&2
  exit 1
fi

args=()
# An empty SOTTO_IROH_RELAY_URL must not look like a configured relay: the
# subcommand reads that variable itself, so pass the flag only when it is set to
# something, and leave step 6 skipped otherwise.
if [ -n "${SOTTO_IROH_RELAY_URL:-}" ]; then
  args+=(--relay-url "$SOTTO_IROH_RELAY_URL")
fi
if [ "${SOTTO_SMOKE_REQUIRE_DIRECT:-0}" = "1" ]; then
  args+=(--require-direct)
fi
if [ "${SOTTO_SMOKE_JSON:-0}" = "1" ]; then
  args+=(--json)
fi

echo "running the connectivity smoke gate (transport spec 9.1)"
# The `${args[@]+...}` guard keeps an empty array from tripping `set -u` on the
# bash 3.2 that ships with macOS.
exec "$binary" smoke ${args[@]+"${args[@]}"}
