#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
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
# SOURCE may be the path the orchestrator is staged at already, in which case it is signed in
# place and nothing is copied.
#
# Usage: stage-orchestrator.sh SOURCE CONTENTS_DIR ENTITLEMENTS_FILE
# Environment:
#   SOTTO_CODESIGN_IDENTITY  Identity to sign with (default: ad-hoc "-").
#   SOTTO_STAGE_NAME         The folder and executable name (default sotto-orchestrator). The
#                            recognizer is staged and signed the same way with sotto-recognizer.
#   SOTTO_TEST_CODESIGN      Tests only: a codesign stand-in. The default is /usr/bin/codesign
#                            and the ops workflow never sets it.
#   SOTTO_TEST_TOOL_DIR      Tests only: a folder searched first for `file` and the other tools.
#
# PATH is fixed to the system directories, so a tool a build step planted elsewhere never runs
# with the signing identity.
set -euo pipefail

PATH="/usr/bin:/bin:/usr/sbin:/sbin"
if [[ -n "${SOTTO_TEST_TOOL_DIR:-}" ]]; then
    PATH="$SOTTO_TEST_TOOL_DIR:$PATH"
fi
export PATH

if [[ $# -ne 3 ]]; then
    echo "usage: stage-orchestrator.sh SOURCE CONTENTS_DIR ENTITLEMENTS_FILE" >&2
    exit 2
fi
source_path="$1"
contents_dir="$2"
entitlements="$3"
stage_name="${SOTTO_STAGE_NAME:-sotto-orchestrator}"
case "$stage_name" in
sotto-orchestrator | sotto-recognizer) ;;
*)
    echo "stage-orchestrator.sh: unknown SOTTO_STAGE_NAME: $stage_name" >&2
    exit 2
    ;;
esac
identity="${SOTTO_CODESIGN_IDENTITY:--}"
codesign_bin="${SOTTO_TEST_CODESIGN:-/usr/bin/codesign}"

sign_args=(--force --options runtime --sign "$identity")
if [[ "$identity" != "-" ]]; then
    sign_args=(--force --options runtime --timestamp --sign "$identity")
fi

if [[ -d "$source_path" ]]; then
    if [[ ! -x "$source_path/$stage_name" ]]; then
        echo "stage-orchestrator.sh: $source_path has no executable $stage_name" >&2
        exit 1
    fi
    echo "==> Staging the orchestrator (folder build) from $source_path"
    dest="$contents_dir/Resources/$stage_name"
    # SOURCE may already be the staged folder (the sign phase signs the unpacked app in place).
    if [[ "$source_path" != "$dest" ]]; then
        rm -rf "$dest"
        mkdir -p "$(dirname "$dest")"
        cp -R "$source_path" "$dest"
    fi
    main="$dest/$stage_name"

    # Every Mach-O under the folder, deepest path first. `file` is matched with [[ ]] (not a
    # pipe into grep -q) so pipefail cannot misread an early grep exit.
    macho_files=()
    while IFS= read -r file; do
        if [[ "$(file -b "$file")" == *Mach-O* ]]; then
            macho_files+=("$file")
        fi
    done < <(find "$dest" -type f | awk -F/ '{print NF " " $0}' | sort -rn | cut -d' ' -f2-)

    # An independent pass by magic bytes over every regular file, so a Mach-O that `file`
    # misreports (or cannot open) fails here and not at Apple's notary scan. Thin and fat
    # Mach-O headers, both byte orders: feedface, feedfacf, cefaedfe, cffaedfe, cafebabe,
    # bebafeca. A Java class file also begins with cafebabe, but its next four bytes hold the
    # class version (45 or more) where a fat Mach-O holds its architecture count (a handful),
    # so a cafebabe file with a count above 30 is not treated as a Mach-O.
    missed=0
    while IFS= read -r file; do
        header="$(od -An -tx1 -N8 "$file" 2>/dev/null | tr -d ' \n')"
        magic="${header:0:8}"
        if [[ "$magic" == "cafebabe" && "${#header}" -eq 16 ]] && ((16#${header:8:8} > 30)); then
            continue
        fi
        case "$magic" in
        cffaedfe | cafebabe | bebafeca | feedfacf | feedface | cefaedfe)
            found=0
            for known in "${macho_files[@]}"; do
                if [[ "$known" == "$file" ]]; then
                    found=1
                    break
                fi
            done
            if [[ "$found" -eq 0 ]]; then
                echo "stage-orchestrator.sh: Mach-O not in the signed set" \
                    "(file(1) missed it): $file" >&2
                missed=1
            fi
            ;;
        esac
    done < <(find "$dest" -type f)
    if [[ "$missed" -ne 0 ]]; then
        exit 1
    fi

    # Nested Mach-O first, deepest path first; the main executable is signed last.
    for file in "${macho_files[@]}"; do
        [[ "$file" == "$main" ]] && continue
        "$codesign_bin" "${sign_args[@]}" "$file"
    done
    "$codesign_bin" "${sign_args[@]}" --entitlements "$entitlements" "$main"

    # Verify the result, so a Mach-O that detection missed or signing skipped fails here
    # and not at Apple's notary scan: a valid signature with the hardened runtime flag on
    # every file (and, for a real identity, a secure timestamp).
    failed=0
    for file in "${macho_files[@]}"; do
        if ! "$codesign_bin" --verify --strict "$file" >/dev/null 2>&1; then
            echo "stage-orchestrator.sh: no valid signature: $file" >&2
            failed=1
            continue
        fi
        details="$("$codesign_bin" -dvv "$file" 2>&1 || true)"
        if ! grep -Eq "flags=[^ ]*runtime" <<<"$details"; then
            echo "stage-orchestrator.sh: hardened runtime flag missing: $file" >&2
            failed=1
        elif [[ "$identity" != "-" && "$details" != *Timestamp=* ]]; then
            echo "stage-orchestrator.sh: secure timestamp missing: $file" >&2
            failed=1
        fi
    done
    if [[ "$failed" -ne 0 ]]; then
        exit 1
    fi
elif [[ -x "$source_path" ]]; then
    if [[ -d "$(dirname "$source_path")/_internal" ]]; then
        echo "stage-orchestrator.sh: $source_path sits beside an _internal directory, so it is" \
            "part of a folder build. Pass the folder $(dirname "$source_path") instead." >&2
        exit 1
    fi
    echo "==> Staging the orchestrator (single binary) from $source_path"
    mkdir -p "$contents_dir/MacOS"
    main="$contents_dir/MacOS/sotto-orchestrator"
    if [[ "$source_path" != "$main" ]]; then
        cp "$source_path" "$main"
    fi
    "$codesign_bin" "${sign_args[@]}" --entitlements "$entitlements" "$main"
else
    echo "stage-orchestrator.sh: not an executable file or folder: $source_path" >&2
    exit 1
fi
