#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Stage and sign the bundled orchestrator inside an app's Contents directory.
#
# SOURCE is either the PyInstaller onedir folder (sotto-orchestrator plus _internal) or a
# single prebuilt binary (the SOTTO_ORCHESTRATOR_BIN dev override).
#   folder build  -> Contents/Resources/sotto-orchestrator/   (the supervisor resolves it first)
#   single binary -> Contents/MacOS/sotto-orchestrator
#
# Signing is inside out: every nested Mach-O (dylibs, extension modules), deepest path
# first, then the main executable last, which alone gets the entitlements file. codesign
# does not recurse into plain folders, and an outer signature over an unsigned inner file
# fails notarization. Hardened runtime is on for every file; the secure timestamp is added
# only for a real identity.
#
# Usage: stage-orchestrator.sh SOURCE CONTENTS_DIR ENTITLEMENTS_FILE
# Environment:
#   SOTTO_CODESIGN_IDENTITY  Identity to sign with (default: ad-hoc "-").
#   CODESIGN                 codesign binary (default: codesign; tests substitute a stub).
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "usage: stage-orchestrator.sh SOURCE CONTENTS_DIR ENTITLEMENTS_FILE" >&2
    exit 2
fi
source_path="$1"
contents_dir="$2"
entitlements="$3"
identity="${SOTTO_CODESIGN_IDENTITY:--}"
codesign_bin="${CODESIGN:-codesign}"

sign_args=(--force --options runtime --sign "$identity")
if [[ "$identity" != "-" ]]; then
    sign_args=(--force --options runtime --timestamp --sign "$identity")
fi

if [[ -d "$source_path" ]]; then
    if [[ ! -x "$source_path/sotto-orchestrator" ]]; then
        echo "stage-orchestrator.sh: $source_path has no executable sotto-orchestrator" >&2
        exit 1
    fi
    echo "==> Staging the orchestrator (folder build) from $source_path"
    dest="$contents_dir/Resources/sotto-orchestrator"
    rm -rf "$dest"
    mkdir -p "$(dirname "$dest")"
    cp -R "$source_path" "$dest"
    main="$dest/sotto-orchestrator"

    # Nested Mach-O first, deepest path first; the main executable is signed last.
    while IFS= read -r file; do
        [[ "$file" == "$main" ]] && continue
        if file -b "$file" | grep -q "Mach-O"; then
            "$codesign_bin" "${sign_args[@]}" "$file"
        fi
    done < <(find "$dest" -type f | awk -F/ '{print NF " " $0}' | sort -rn | cut -d' ' -f2-)
    "$codesign_bin" "${sign_args[@]}" --entitlements "$entitlements" "$main"
elif [[ -x "$source_path" ]]; then
    echo "==> Staging the orchestrator (single binary) from $source_path"
    mkdir -p "$contents_dir/MacOS"
    main="$contents_dir/MacOS/sotto-orchestrator"
    cp "$source_path" "$main"
    "$codesign_bin" "${sign_args[@]}" --entitlements "$entitlements" "$main"
else
    echo "stage-orchestrator.sh: not an executable file or folder: $source_path" >&2
    exit 1
fi
