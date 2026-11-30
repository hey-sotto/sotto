#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Print the sha256 of every file the release sign phase executes or reads as code, one
# `<sha256>  <path>` line per file, paths relative to the repository root, in byte order.
#
# The ops repo pins this output and runs the sign phase only when the checked-out copy still
# prints the pinned text. The owner reviews every change to a listed file before updating the
# pin. Run a trusted copy of this script (the ops repo's own), never the one in the tree it is
# checking: a changed signing script could also change this one.
#
# The list is the sign path: package.sh (its sign mode), stage-orchestrator.sh,
# app/scripts/sign-apk.sh, the orchestrator entitlements, and scripts/release-env.sh, which
# reads the signing environment file. PrintSigningHashesTests parses those scripts for every
# script or entitlements file they name and fails when one is missing here.
#
# Usage: print-signing-hashes.sh
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

signing_files=(
    app/scripts/sign-apk.sh
    mac-app/Signing/orchestrator.entitlements
    mac-app/scripts/package.sh
    mac-app/scripts/stage-orchestrator.sh
    scripts/release-env.sh
)

cd "$root"
for file in "${signing_files[@]}"; do
    [[ -f "$file" ]] || {
        echo "print-signing-hashes.sh: missing $file" >&2
        exit 1
    }
done
printf '%s\n' "${signing_files[@]}" | LC_ALL=C sort | while IFS= read -r file; do
    printf '%s  %s\n' "$(shasum -a 256 "$file" | cut -d' ' -f1)" "$file"
done
