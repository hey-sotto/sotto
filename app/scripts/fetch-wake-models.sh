#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Fetch the gitignored "Hey Sotto" wake-word models into the app's assets/oww, from the GitHub
# release named in app/wakeword-models.sha256, and verify every SHA-256 before installing any.
# Release builds and developers building from source use the same script.
#
# Usage: app/scripts/fetch-wake-models.sh [destination directory]
#        (default: app/app/src/main/assets/oww)
#
# Needs the GitHub CLI (`gh`), authenticated (GH_TOKEN or `gh auth login`). Fails, naming each
# file, when a listed model is missing from the release or its checksum differs. Nothing is
# copied into the destination unless all five files verify.
set -euo pipefail

app_dir="$(cd "$(dirname "$0")/.." && pwd)"
list="${SOTTO_WAKE_MODELS_LIST:-$app_dir/wakeword-models.sha256}"
dest="${1:-$app_dir/app/src/main/assets/oww}"

fail() {
    echo "error: $*" >&2
    exit 1
}

[[ -f "$list" ]] || fail "checksum list not found: $list"
tag="$(sed -n 's/^release-tag[[:space:]]\{1,\}//p' "$list" | head -n 1)"
[[ -n "$tag" ]] || fail "no 'release-tag <tag>' line in $list"
command -v gh >/dev/null 2>&1 || fail "the GitHub CLI (gh) is required to download the wake-word models."

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

gh release download "$tag" --dir "$work" --clobber || fail "could not download release $tag (is gh authenticated, and does the release exist?)"

bad=0
names=()
while read -r sum name; do
    [[ -z "$sum" || "$sum" == \#* || "$sum" == release-tag ]] && continue
    names+=("$name")
    if [[ ! -f "$work/$name" ]]; then
        echo "error: $name is missing from release $tag" >&2
        bad=1
        continue
    fi
    actual="$(sha256_of "$work/$name")"
    if [[ "$actual" != "$sum" ]]; then
        echo "error: $name has sha256 $actual, expected $sum" >&2
        bad=1
    fi
done < "$list"
[[ ${#names[@]} -gt 0 ]] || fail "$list lists no files"
[[ "$bad" -eq 0 ]] || fail "wake-word models from release $tag failed verification; nothing was installed."

mkdir -p "$dest"
for name in "${names[@]}"; do
    cp "$work/$name" "$dest/$name"
done
echo "Installed ${#names[@]} wake-word models from $tag into $dest"
