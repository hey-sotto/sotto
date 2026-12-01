#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Read named keys from the release runner's ~/.config/sotto/release.env. Release workflow
# steps use it so each step sees only the keys it needs (the Gradle build gets no
# Android keystore paths in its environment; the files stay readable to the same user, so
# the real boundary is the sign phase run as a separate macOS user).
#
# Run it as `/usr/bin/env -i HOME=... PATH=... /bin/bash -p /abs/path/scripts/release-env.sh ...`
# from the pinned checkout. `-p` ignores BASH_ENV, SHELLOPTS and imported functions.
#
# Usage: scripts/release-env.sh print KEY...           print KEY=value for each named key present
#        scripts/release-env.sh run KEY[,KEY...] -- CMD...   run CMD with those keys in its environment
#
# The file is read from $SOTTO_RELEASE_ENV, default ~/.config/sotto/release.env. Parsing is
# deliberately forgiving: CRLF line endings, a last line with no newline, a leading `export `,
# whitespace around the key and the value, and one pair of surrounding quotes are all accepted.
# Only the named keys are returned; every other line is ignored. The first `=` splits key from
# value, and a trailing `=` in a value is kept. `print` writes values to stdout,
# so only aim it at $GITHUB_ENV for non-secret keys. Works with the macOS system bash 3.2.
# Drop imported shell functions first: this script holds the signing keys.
builtin unset -f unset set 2>/dev/null || true
for imported_function in $(builtin compgen -A function); do
    builtin unset -f "$imported_function"
done
builtin unset imported_function
builtin set -euo pipefail

# Fix PATH before anything else runs: this script holds the signing keys, so it never finds
# `env` or any other tool through the caller's PATH.
caller_path="${PATH:-}"
PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export PATH

env_file="${SOTTO_RELEASE_ENV:-$HOME/.config/sotto/release.env}"

fail() {
    echo "error: $*" >&2
    exit 1
}

# Print KEY=value for every wanted key found in the file, in file order (a later duplicate wins
# wherever the output is applied). Written for bash 3.2, the macOS system bash.
emit() {
    local wanted=" $* " line key value
    local dq='^"(.*)"$' sq="^'(.*)'\$"
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" == *=* ]] || continue
        key="${line%%=*}"
        value="${line#*=}"
        key="$(trim "${key%$'\r'}")"
        value="$(trim "${value%$'\r'}")"
        key="${key#export }"
        key="$(trim "$key")"
        [[ "$wanted" == *" $key "* ]] || continue
        if [[ "$value" =~ $dq ]] || [[ "$value" =~ $sq ]]; then
            value="${BASH_REMATCH[1]}"
        fi
        printf '%s=%s\n' "$key" "$value"
    done < "$env_file"
}

# Strip leading and trailing whitespace (spaces and tabs).
trim() {
    local s="$1"
    s="${s#"${s%%[![:space:]]*}"}"
    s="${s%"${s##*[![:space:]]}"}"
    printf '%s' "$s"
}

[[ -f "$env_file" ]] || fail "$env_file not found on this runner."

case "${1:-}" in
    print)
        shift
        emit "$@"
        ;;
    run)
        [[ $# -ge 4 && "$3" == "--" ]] || fail "usage: release-env.sh run KEY[,KEY...] -- CMD..."
        keys="${2//,/ }"
        shift 3
        pairs=()
        # shellcheck disable=SC2086
        while IFS= read -r line; do
            [[ -n "$line" ]] && pairs+=("$line")
        done < <(emit $keys)
        # The command keeps the caller's PATH; only this script's own lookups are pinned.
        exec /usr/bin/env "PATH=$caller_path" ${pairs[@]+"${pairs[@]}"} "$@"
        ;;
    *)
        fail "usage: release-env.sh print KEY... | run KEY[,KEY...] -- CMD..."
        ;;
esac
