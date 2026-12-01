#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Sign a release .dmg with the offline update key and write the update feed Pages serves.
# Run it on the owner's laptop after the release workflow has filled a draft release, then
# commit the feed. The private key is read from a file and never leaves this machine.
#
# Usage: mac-app/scripts/make-appcast.sh --dmg <Sotto-X.Y.Z.dmg> --key <private-key-file>
#                                        --public-key <b64> [--out <feed>] [--version <X.Y.Z>]
#                                        [--url <https url>] [--summary <text>]
#
#   --dmg      the release disk image downloaded from the draft release.
#   --key      a file holding the base64 private key from `sotto-package keygen`. It must live
#              outside any git work tree and readable by you alone (mode 600 or 400); the
#              script refuses a key in a work tree of any repository or readable by others.
#   --public-key  the public half from `keygen`, the value in release.env. The script checks
#              the signature against it before writing, so a wrong key file fails here and
#              not on every installed app. SOTTO_UPDATE_PUBLIC_KEY is the fallback.
#   --out      the feed to write (default: docs/appcast.xml, which Pages serves).
#   --version  the release version (default: read from the Sotto-X.Y.Z.dmg file name).
#   --url      the HTTPS download URL of the .dmg (default: the GitHub release asset for the tag).
#   --summary  one short line of what changed.
#
# Environment:
#   SOTTO_UPDATE_PUBLIC_KEY   the public key, when --public-key is not given.
#   SOTTO_PACKAGE   path to a built sotto-package binary (default: swift run in mac-app).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
mac_app_dir="$repo_root/mac-app"

fail() {
    echo "make-appcast.sh: $*" >&2
    exit 1
}

dmg="" key="" public_key="${SOTTO_UPDATE_PUBLIC_KEY:-}" out="$repo_root/docs/appcast.xml" version="" url="" summary=""
while [[ $# -gt 0 ]]; do
    [[ $# -ge 2 ]] || fail "$1 needs a value"
    case "$1" in
        --dmg) dmg="$2" ;;
        --key) key="$2" ;;
        --public-key) public_key="$2" ;;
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

# Resolve a symlink first so every check below runs on the file that holds the key.
key_dir="$(cd "$(dirname "$key")" && pwd -P)"
key="$key_dir/$(basename "$key")"
if [[ -L "$key" ]]; then
    link_target="$(readlink "$key")"
    [[ "$link_target" == /* ]] || link_target="$key_dir/$link_target"
    [[ -f "$link_target" ]] || fail "the key link $key does not point at a file"
    key_dir="$(cd "$(dirname "$link_target")" && pwd -P)"
    key="$key_dir/$(basename "$link_target")"
    [[ ! -L "$key" ]] || fail "the key is a chain of symlinks ($key). Pass the real file."
fi
case "$key_dir/" in
    "$repo_root"/*) fail "the private key is inside this repository ($key_dir). Keep it offline, outside the checkout." ;;
esac
# Fail closed: only a clean "not a git repository" answer counts as outside a work tree.
command -v git >/dev/null 2>&1 || fail "could not check whether the private key is in a git work tree: git is not installed"
git_out="$(LC_ALL=C git -C "$key_dir" rev-parse --is-inside-work-tree 2>&1)" && git_rc=0 || git_rc=$?
if [[ $git_rc -eq 0 ]]; then
    [[ "$git_out" == "true" ]] && fail "the private key is inside a git work tree ($key_dir). Keep it outside every repository."
elif [[ "$git_out" != *"not a git repository"* ]]; then
    fail "could not check whether the private key is in a git work tree ($key_dir): $git_out"
fi

if [[ -z "$version" ]]; then
    base="$(basename "$dmg")"
    [[ "$base" =~ ^Sotto-([0-9]+\.[0-9]+\.[0-9]+)\.dmg$ ]] \
        || fail "cannot read the version from '$base'; pass --version"
    version="${BASH_REMATCH[1]}"
fi
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "version '$version' is not X.Y.Z"

if [[ -z "$url" ]]; then
    url="https://github.com/hey-sotto/sotto/releases/download/v$version/Sotto-$version.dmg"
fi
[[ "$url" == https://* ]] || fail "the download URL must be https: $url"

key_mode="$(stat -f %Lp "$key" 2>/dev/null || stat -c %a "$key")"
case "$key_mode" in
    600|400) ;;
    *) fail "the private key is readable by group or others (mode $key_mode). Run: chmod 600 \"$key\"" ;;
esac
[[ -n "$public_key" ]] || fail "a public key is required: pass --public-key or set SOTTO_UPDATE_PUBLIC_KEY"

if [[ -n "${SOTTO_PACKAGE:-}" ]]; then
    packager=("$SOTTO_PACKAGE")
else
    packager=(swift run --quiet --configuration release --package-path "$mac_app_dir" sotto-package)
fi

signature="$("${packager[@]}" sign --key "$key" --file "$dmg")"
[[ -n "$signature" ]] || fail "signing produced no signature"
"${packager[@]}" verify --public-key "$public_key" --signature "$signature" --file "$dmg" \
    || fail "the signature does not match the public key; the key file is not the pair of $public_key"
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
