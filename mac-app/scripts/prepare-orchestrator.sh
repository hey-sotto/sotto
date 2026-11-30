#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# The orchestrator step of package.sh: build the PyInstaller onedir folder (or take the
# SOTTO_ORCHESTRATOR_BIN dev override, a prebuilt folder or single binary), then stage and
# sign it with stage-orchestrator.sh. A failed build fails the package.
#
# Usage: prepare-orchestrator.sh DIST_DIR CONTENTS_DIR ENTITLEMENTS_FILE
# Environment:
#   SOTTO_ORCHESTRATOR_BIN   Dev override; when set, nothing is built.
#   SOTTO_CODESIGN_IDENTITY  Passed through to stage-orchestrator.sh.
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "usage: prepare-orchestrator.sh DIST_DIR CONTENTS_DIR ENTITLEMENTS_FILE" >&2
    exit 2
fi
dist_dir="$1"
contents_dir="$2"
entitlements="$3"
scripts_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

orchestrator_bin="${SOTTO_ORCHESTRATOR_BIN:-}"
if [[ -n "$orchestrator_bin" ]]; then
    echo "==> Using the SOTTO_ORCHESTRATOR_BIN override: $orchestrator_bin (not building)"
    source_path="$orchestrator_bin"
else
    echo "==> Building the orchestrator (PyInstaller onedir)"
    build_dir="$dist_dir/orchestrator-build"
    "$scripts_dir/build-orchestrator.sh" "$build_dir"
    source_path="$build_dir/sotto-orchestrator"
fi
"$scripts_dir/stage-orchestrator.sh" "$source_path" "$contents_dir" "$entitlements"
