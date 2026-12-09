#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
#
# The template renderer install.sh uses, split out so it can be sourced and tested
# without loading any LaunchAgent. Source it after sotto-mini.env has been loaded;
# it defines `render TEMPLATE`, which prints the template with every @TOKEN@ filled.

# Escape a value for use as a sed replacement with `|` as the delimiter: a backslash,
# an ampersand (the whole match) and the delimiter itself are all special there.
sed_escape() {
    printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'
}

# Escape a value for use inside an XML text node (a plist <string>): `&`, `<`, `>`.
xml_escape() {
    printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

# Escape a value for a plist string and then for the sed replacement, which is how
# every token value reaches the template.
plist_value() {
    sed_escape "$(xml_escape "$1")"
}

# The plist <key>/<string> pair for SOTTO_SEARXNG_URL, or nothing when it is unset or
# empty. Omitting the key (rather than writing an empty string) matches the mac-app,
# which never exports an empty SOTTO_SEARXNG_URL. The value is XML-escaped first, since
# a plist string is XML and a URL query commonly carries an ampersand.
searxng_env() {
    local url="${SOTTO_SEARXNG_URL:-}"
    if [[ -z "$url" ]]; then
        return 0
    fi
    printf '<key>SOTTO_SEARXNG_URL</key><string>%s</string>' "$(xml_escape "$url")"
}

render() {
    # Substitute @TOKEN@ placeholders with the sourced values. Every token used in
    # the templates is listed here, so a missing one fails loud rather than shipping
    # a literal @TOKEN@ into a running service.
    local searxng
    searxng="$(sed_escape "$(searxng_env)")"
    # Every value is XML-escaped (it lands in a plist string) and then sed-escaped: a path
    # or URL carrying `&`, `<`, `|`, or a backslash would otherwise break the plist or end
    # the substitution early. The SearXNG pair is built and escaped on its own.
    sed \
        -e "s|@SOTTO_HOME@|$(plist_value "${SOTTO_HOME}")|g" \
        -e "s|@ORCH_BIN@|$(plist_value "${ORCH_BIN}")|g" \
        -e "s|@SIDECAR_BIN@|$(plist_value "${SIDECAR_BIN}")|g" \
        -e "s|@OLLAMA_BIN@|$(plist_value "${OLLAMA_BIN}")|g" \
        -e "s|@AUTOBUMP_BIN@|$(plist_value "${AUTOBUMP_BIN:-}")|g" \
        -e "s|@SOTTO_REPO@|$(plist_value "${SOTTO_REPO:-}")|g" \
        -e "s|@OLLAMA_KEEP_ALIVE@|$(plist_value "${OLLAMA_KEEP_ALIVE:--1}")|g" \
        -e "s|@SOTTO_ORCH_HOST@|$(plist_value "${SOTTO_ORCH_HOST:-127.0.0.1}")|g" \
        -e "s|@SOTTO_ORCH_PORT@|$(plist_value "${SOTTO_ORCH_PORT:-8000}")|g" \
        -e "s|@SOTTO_TOOLS_ENABLED@|$(plist_value "${SOTTO_TOOLS_ENABLED:-1}")|g" \
        -e "s|@SOTTO_SEARXNG_ENV@|${searxng}|g" \
        -e "s|@DATABASE_URL@|$(plist_value "${DATABASE_URL}")|g" \
        -e "s|@SOTTO_IROH_BIND_PORT@|$(plist_value "${SOTTO_IROH_BIND_PORT:-0}")|g" \
        "$1"
}
