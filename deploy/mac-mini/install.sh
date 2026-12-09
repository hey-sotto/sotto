#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
#
# Render the sotto LaunchAgents from sotto-mini.env and load them, so the
# orchestrator, iroh sidecar, and Ollama start on login and restart on crash.
# Idempotent: re-run after editing sotto-mini.env or a plist template to reload.
# See README.md. Run as the SOTTO_USER (not root): these are LaunchAgents in the
# user's GUI session, which is what gives Ollama the Metal GPU.
#
#   ./install.sh                  render and load every agent
#   ./install.sh --autobump-only  render and load only the three autobump agents
#
# On a Mac whose services the sotto Mac app manages, use --autobump-only: a plain run
# would replace the app's orchestrator, sidecar and Ollama agents with these templates.
set -euo pipefail

autobump_only=0
case "${1:-}" in
    "") ;;
    --autobump-only) autobump_only=1 ;;
    *) echo "usage: install.sh [--autobump-only]" >&2; exit 2 ;;
esac

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$here/sotto-mini.env"
if [[ ! -f "$env_file" ]]; then
    echo "install.sh: $env_file not found. Copy sotto-mini.env.example and edit it." >&2
    exit 1
fi
# shellcheck disable=SC1090
set -a; source "$env_file"; set +a

: "${SOTTO_HOME:?set SOTTO_HOME in sotto-mini.env}"
if [[ "$autobump_only" == "1" ]]; then
    : "${SOTTO_AUTOBUMP:?--autobump-only needs SOTTO_AUTOBUMP=1 in sotto-mini.env}"
    if [[ "$SOTTO_AUTOBUMP" != "1" ]]; then
        echo "install.sh: --autobump-only needs SOTTO_AUTOBUMP=1" >&2
        exit 1
    fi
    # The other agents are never rendered, but the shared renderer reads these names.
    : "${ORCH_BIN:=}" "${SIDECAR_BIN:=}" "${OLLAMA_BIN:=}" "${DATABASE_URL:=}"
else
    : "${ORCH_BIN:?}" "${SIDECAR_BIN:?}" "${OLLAMA_BIN:?}"
fi
if [[ "${SOTTO_AUTOBUMP:-0}" == "1" ]]; then
    : "${AUTOBUMP_BIN:?set AUTOBUMP_BIN in sotto-mini.env}" "${SOTTO_REPO:?set SOTTO_REPO in sotto-mini.env}"
fi

agents_dir="$HOME/Library/LaunchAgents"
if [[ "$autobump_only" == "1" ]]; then
    mkdir -p "$agents_dir" "$SOTTO_HOME/logs"
else
    mkdir -p "$agents_dir" "$SOTTO_HOME/logs" "$SOTTO_HOME/run" "$SOTTO_HOME/config" \
        "$SOTTO_HOME/secrets" "$SOTTO_HOME/sidecar"
    chmod 700 "$SOTTO_HOME/secrets"
fi

# shellcheck source=render.sh
source "$here/render.sh"

domain="gui/$(id -u)"
for template in "$here"/launchd/*.plist.template; do
    label="$(basename "$template" .plist.template)"
    if [[ "$autobump_only" == "1" && "$label" != com.doyled-it.sotto.autobump-* ]]; then
        continue
    fi
    # The autobump agents are opt-in: only SOTTO_AUTOBUMP=1 loads them.
    if [[ "$label" == com.doyled-it.sotto.autobump-* && "${SOTTO_AUTOBUMP:-0}" != "1" ]]; then
        # Also unload a copy loaded earlier, so unsetting the flag turns the agents off.
        launchctl bootout "$domain/$label" 2>/dev/null || true
        echo "skipped $label (set SOTTO_AUTOBUMP=1 to load)"
        continue
    fi
    target="$agents_dir/$label.plist"
    render "$template" >"$target"
    plutil -lint "$target" >/dev/null
    # Reload cleanly: bootout an existing instance (ignore "not loaded"), then bootstrap.
    launchctl bootout "$domain/$label" 2>/dev/null || true
    launchctl bootstrap "$domain" "$target"
    launchctl enable "$domain/$label"
    echo "loaded $label"
done

echo
echo "Loaded. Check status with:  launchctl print gui/$(id -u)/com.doyled-it.sotto.orchestrator"
echo "Logs are under:            $SOTTO_HOME/logs/"
