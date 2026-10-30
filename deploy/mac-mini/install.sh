#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Render the SOTTO LaunchAgents from sotto-mini.env and load them, so the
# orchestrator, iroh sidecar, and Ollama start on login and restart on crash.
# Idempotent: re-run after editing sotto-mini.env or a plist template to reload.
# See README.md. Run as the SOTTO_USER (not root): these are LaunchAgents in the
# user's GUI session, which is what gives Ollama the Metal GPU.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$here/sotto-mini.env"
if [[ ! -f "$env_file" ]]; then
    echo "install.sh: $env_file not found. Copy sotto-mini.env.example and edit it." >&2
    exit 1
fi
# shellcheck disable=SC1090
set -a; source "$env_file"; set +a

: "${SOTTO_HOME:?set SOTTO_HOME in sotto-mini.env}"
: "${ORCH_BIN:?}" "${SIDECAR_BIN:?}" "${OLLAMA_BIN:?}"

agents_dir="$HOME/Library/LaunchAgents"
mkdir -p "$agents_dir" "$SOTTO_HOME/logs" "$SOTTO_HOME/run" "$SOTTO_HOME/config" \
    "$SOTTO_HOME/secrets" "$SOTTO_HOME/sidecar"
chmod 700 "$SOTTO_HOME/secrets"

render() {
    # Substitute @TOKEN@ placeholders with the sourced values. Every token used in
    # the templates is listed here, so a missing one fails loud rather than shipping
    # a literal @TOKEN@ into a running service.
    sed \
        -e "s|@SOTTO_HOME@|${SOTTO_HOME}|g" \
        -e "s|@ORCH_BIN@|${ORCH_BIN}|g" \
        -e "s|@SIDECAR_BIN@|${SIDECAR_BIN}|g" \
        -e "s|@OLLAMA_BIN@|${OLLAMA_BIN}|g" \
        -e "s|@OLLAMA_KEEP_ALIVE@|${OLLAMA_KEEP_ALIVE:--1}|g" \
        -e "s|@SOTTO_ORCH_HOST@|${SOTTO_ORCH_HOST:-127.0.0.1}|g" \
        -e "s|@SOTTO_ORCH_PORT@|${SOTTO_ORCH_PORT:-8000}|g" \
        -e "s|@SOTTO_TOOLS_ENABLED@|${SOTTO_TOOLS_ENABLED:-1}|g" \
        -e "s|@SOTTO_SEARXNG_URL@|${SOTTO_SEARXNG_URL:-}|g" \
        -e "s|@DATABASE_URL@|${DATABASE_URL}|g" \
        -e "s|@SOTTO_IROH_BIND_PORT@|${SOTTO_IROH_BIND_PORT:-0}|g" \
        "$1"
}

domain="gui/$(id -u)"
for template in "$here"/launchd/*.plist.template; do
    label="$(basename "$template" .plist.template)"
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
