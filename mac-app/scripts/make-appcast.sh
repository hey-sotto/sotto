#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Sign a release .dmg with the offline update key and write the update feed Pages serves.
# Run it on the owner's laptop after the release workflow has filled a draft release, then
# commit the feed. The private key is read from a file and never leaves this machine.
#
# Usage: mac-app/scripts/make-appcast.sh --dmg <Sotto-X.Y.Z.dmg> --key <private-key-file>
#                                        [--out <feed>] [--version <X.Y.Z>] [--url <https url>]
#                                        [--summary <text>]
#
#   --dmg      the release disk image downloaded from the draft release.
#   --key      a file holding the base64 private key from `sotto-package keygen`. It must live
#              outside this repository; the script refuses a key path inside the checkout.
#   --out      the feed to write (default: docs/appcast.xml, which Pages serves).
#   --version  the release version (default: read from the Sotto-X.Y.Z.dmg file name).
#   --url      the HTTPS download URL of the .dmg (default: the GitHub release asset for the tag).
#   --summary  one short line of what changed.
#
# Environment:
#   SOTTO_PACKAGE   path to a built sotto-package binary (default: swift run in mac-app).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
mac_app_dir="$repo_root/mac-app"

fail() {
    echo "make-appcast.sh: $*" >&2
    exit 1
}

dmg="" key="" out="$repo_root/docs/appcast.xml" version="" url="" summary=""
while [[ $# -gt 0 ]]; do
    [[ $# -ge 2 ]] || fail "$1 needs a value"
    case "$1" in
        --dmg) dmg="$2" ;;
        --key) key="$2" ;;
        --out) out="$2" ;;
        --version) version="$2" ;;
        --url) url="$2" ;;
        --summary) summary="$2" ;;
        *) fail "unknown option $1" ;;
    esac
    shift 2
done

[[ -n "$dmg" && -f "$dmg" ]] || fail "--dmg must name an existing .dmg"
[[ -n "$key" && -f "$key" ]] || fail "--key must name the private key file"

key_dir="$(cd "$(dirname "$key")" && pwd -P)"
case "$key_dir/" in
    "$repo_root"/*) fail "the private key is inside this repository ($key_dir). Keep it offline, outside the checkout." ;;
esac

if [[ -z "$version" ]]; then
    base="$(basename "$dmg")"
    [[ "$base" =~ ^Sotto-([0-9]+\.[0-9]+\.[0-9]+)\.dmg$ ]] \
        || fail "cannot read the version from '$base'; pass --version"
    version="${BASH_REMATCH[1]}"
fi
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "version '$version' is not X.Y.Z"

if [[ -z "$url" ]]; then
    url="https://github.com/doyled-it/sotto/releases/download/v$version/Sotto-$version.dmg"
fi
[[ "$url" == https://* ]] || fail "the download URL must be https: $url"

if [[ -n "${SOTTO_PACKAGE:-}" ]]; then
    packager=("$SOTTO_PACKAGE")
else
    packager=(swift run --quiet --configuration release --package-path "$mac_app_dir" sotto-package)
fi

signature="$("${packager[@]}" sign --key "$key" --file "$dmg")"
[[ -n "$signature" ]] || fail "signing produced no signature"
length="$(stat -f%z "$dmg" 2>/dev/null || stat -c%s "$dmg")"

args=(appcast --version "$version" --url "$url" --length "$length" --signature "$signature")
[[ -n "$summary" ]] && args+=(--summary "$summary")

# Render to a temp file first so a failure never leaves a half-written feed behind.
mkdir -p "$(dirname "$out")"
tmp="$(mktemp "$out.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
"${packager[@]}" "${args[@]}" > "$tmp"
mv "$tmp" "$out"
trap - EXIT
echo "wrote $out for Sotto $version ($length bytes)"
