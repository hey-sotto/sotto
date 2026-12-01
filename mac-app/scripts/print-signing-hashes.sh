#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Print the sha256 of every file the release sign phase executes or reads as code, one
# `<sha256>  <path>` line per file, paths relative to the checkout root, in byte order.
#
# The ops repo pins this output and runs the sign phase only when the checkout it is about to
# sign from still prints the pinned text. The owner reviews every change to a listed file before
# updating the pin. Run the ops repo's own trusted copy of this script, never the one in the tree
# it is checking (a changed signing script could also change this one), and pass the checkout
# directory as the argument: the files hashed are the ones in THAT tree.
#
# A listed path, or any directory above it inside the checkout, that is a symlink is refused, so
# the printed text cannot stay the same while the bytes behind a link change. The sign path is:
# package.sh (its sign mode), stage-orchestrator.sh, app/scripts/sign-apk.sh, the orchestrator
# entitlements and scripts/release-env.sh, which reads the signing environment file.
# PrintSigningHashesTests parses those scripts for every repo path they name and fails when one is
# missing here.
#
# Usage: print-signing-hashes.sh CHECKOUT_DIR
set -euo pipefail

PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export PATH

if [[ $# -ne 1 || ! -d "$1" ]]; then
    echo "usage: print-signing-hashes.sh CHECKOUT_DIR" >&2
    exit 2
fi
root="$(cd "$1" && pwd -P)"

signing_files=(
    app/scripts/sign-apk.sh
    mac-app/Signing/orchestrator.entitlements
    mac-app/scripts/package.sh
    mac-app/scripts/stage-orchestrator.sh
    scripts/release-env.sh
)

for file in "${signing_files[@]}"; do
    walk="$root"
    IFS=/ read -r -a parts <<<"$file"
    for part in "${parts[@]}"; do
        walk="$walk/$part"
        if [[ -L "$walk" ]]; then
            echo "print-signing-hashes.sh: refusing symlink $walk (in $file)" >&2
            exit 1
        fi
    done
    [[ -f "$walk" ]] || {
        echo "print-signing-hashes.sh: missing $file in $root" >&2
        exit 1
    }
done
printf '%s\n' "${signing_files[@]}" | LC_ALL=C sort | while IFS= read -r file; do
    printf '%s  %s\n' "$(shasum -a 256 "$root/$file" | cut -d' ' -f1)" "$file"
done
