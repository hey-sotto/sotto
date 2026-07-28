#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Default-deny inbound on the mini, allowing only loopback and (when the
# directly-reachable posture is used, transport.md 6.4) the single iroh UDP port.
# SOTTO needs no inbound HTTP: the phone dials the Mac over iroh, which is
# outbound-initiated, and the only optional listener is that one UDP port.
#
# Uses pf (the packet filter), because the macOS Application Firewall is
# per-application, not per-port, and cannot express "one UDP port, nothing else".
# Run with sudo. Re-run to reapply. `sudo pfctl -a com.doyled-it.sotto -F all`
# then `sudo pfctl -d` (if you had pf off) undoes it.
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
    echo "firewall.sh: run with sudo (pf needs root)." >&2
    exit 1
fi

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$here/sotto-mini.env"
# shellcheck disable=SC1090
[[ -f "$env_file" ]] && { set -a; source "$env_file"; set +a; }

port="${SOTTO_IROH_BIND_PORT:-0}"
anchor="com.doyled-it.sotto"
rules="$(mktemp -t sotto-pf)"
trap 'rm -f "$rules"' EXIT

{
    echo "# SOTTO inbound policy (loaded into pf anchor $anchor)."
    echo "set block-policy drop"
    echo "# Loopback is always allowed; local services talk over 127.0.0.1 and the socket."
    echo "pass quick on lo0 all"
    echo "# Keep established/related return traffic for outbound-initiated connections."
    echo "pass out quick all keep state"
    if [[ "$port" =~ ^[1-9][0-9]*$ ]]; then
        echo "# The one inbound listener: the iroh UDP port (directly-reachable posture)."
        echo "pass in quick proto udp from any to any port $port keep state"
        echo "firewall.sh: allowing inbound UDP $port for the iroh direct posture" >&2
    else
        echo "firewall.sh: SOTTO_IROH_BIND_PORT is 0/unset; opening NO inbound port" >&2
        echo "  (fine for the relay/outbound-only posture; set a fixed port to pin the direct one)" >&2
    fi
    echo "# Everything else inbound is denied."
    echo "block drop in all"
} >"$rules"

# Load the rules into a named anchor and make sure pf is enabled.
pfctl -a "$anchor" -f "$rules"
pfctl -E 2>/dev/null || true
echo "firewall.sh: applied. Review with:  sudo pfctl -a $anchor -sr"
