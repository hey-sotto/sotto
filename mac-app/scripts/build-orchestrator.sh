#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Build the self-contained orchestrator (PyInstaller onedir) for the .dmg.
#
# Runs from server/orchestrator with the build-only `packaging` extra (never `dev`) and
# writes the folder to <output-dir>/sotto-orchestrator/ (the executable plus _internal).
# Nothing is installed outside uv's own cache and data directories: the build environment
# lives under the output folder, and uv may download a managed interpreter into its data
# directory when the pinned Python is not already present.
#
# Usage:
#   ./scripts/build-orchestrator.sh [output-dir]      (default: mac-app/dist/orchestrator-build)
set -euo pipefail

mac_app_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
orchestrator_dir="$mac_app_dir/../server/orchestrator"
output_dir="${1:-$mac_app_dir/dist/orchestrator-build}"

mkdir -p "$output_dir"
output_dir="$(cd "$output_dir" && pwd)"
work_dir="$output_dir/.work"

cd "$orchestrator_dir"
echo "==> Building the orchestrator with PyInstaller (onedir) into $output_dir"
# A private environment under the output folder: the dev venv may hold test-only packages
# (psycopg binary, numpy) that must never be frozen into the shipped app.
# The interpreter is the one the required CI gate tests (ci.yml `uv python install`), so the
# frozen app never ships a Python the suite did not run on. The literal below is kept in step
# with ci.yml by test_build_pins_the_python_version_ci_tests, not by this script. --locked
# fails on a stale uv.lock instead of re-resolving during a package build.
python_version="3.13"
UV_PROJECT_ENVIRONMENT="$output_dir/.venv" uv run --python "$python_version" --locked \
    --extra packaging pyinstaller \
    --noconfirm --clean \
    --distpath "$output_dir" \
    --workpath "$work_dir" \
    packaging/orchestrator.spec
rm -rf "$work_dir" "$output_dir/.venv"

built="$output_dir/sotto-orchestrator"
if [[ ! -x "$built/sotto-orchestrator" || ! -d "$built/_internal" ]]; then
    echo "build-orchestrator.sh: PyInstaller did not produce $built/sotto-orchestrator" >&2
    exit 1
fi
echo "==> Built $built"
