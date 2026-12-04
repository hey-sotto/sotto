#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
#
# Render the Homebrew cask for a published release.
#
#   update-cask.sh v1.2.3 > Casks/sotto.rb
#
# Downloads Sotto-<version>.dmg from the release with gh, computes its sha256,
# and prints the filled-in cask to stdout. Progress goes to stderr.
set -euo pipefail

if [ "$#" -ne 1 ]; then
    echo "usage: update-cask.sh TAG (for example v1.2.3)" >&2
    exit 2
fi

tag="$1"
version="${tag#v}"
repo="hey-sotto/sotto"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if ! [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "update-cask.sh: '$tag' is not a vX.Y.Z tag" >&2
    exit 2
fi

echo "downloading Sotto-${version}.dmg from ${repo} ${tag}" >&2
gh release download "$tag" --repo "$repo" --pattern "Sotto-${version}.dmg" --dir "$work" >&2

sha="$(shasum -a 256 "$work/Sotto-${version}.dmg" | awk '{print $1}')"
echo "sha256 ${sha}" >&2

sed -e "s/@VERSION@/${version}/" -e "s/@SHA256@/${sha}/" "$here/sotto.rb.template"
