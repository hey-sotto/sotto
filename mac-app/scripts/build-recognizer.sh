#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

#
# Build the self-contained recognizer (PyInstaller onedir) for the .dmg.
#
# Runs from server/stt/recognizer with the build-only `packaging` extra (never `dev`) and writes
# the folder to <output-dir>/sotto-recognizer/ (the executable plus _internal). The build then
# runs check-recognizer-bundle.sh, which fails on a GPL or FFmpeg library, a model, or a
# missing libopus. The libopus dylib is supplied through SOTTO_RECOGNIZER_LIBOPUS (an arm64
# build of the pinned upstream source, BSD-3-Clause).
#
# Usage:
#   ./scripts/build-recognizer.sh [output-dir]      (default: mac-app/dist/recognizer-build)
set -euo pipefail

mac_app_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
recognizer_dir="$mac_app_dir/../server/stt/recognizer"
output_dir="${1:-$mac_app_dir/dist/recognizer-build}"

mkdir -p "$output_dir"
output_dir="$(cd "$output_dir" && pwd)"
work_dir="$output_dir/.work"

cd "$recognizer_dir"
echo "==> Building the recognizer with PyInstaller (onedir) into $output_dir"
python_version="3.13"
UV_PROJECT_ENVIRONMENT="$output_dir/.venv" uv run --python "$python_version" --locked \
    --extra packaging pyinstaller \
    --noconfirm --clean \
    --distpath "$output_dir" \
    --workpath "$work_dir" \
    packaging/recognizer.spec
rm -rf "$work_dir" "$output_dir/.venv"

built="$output_dir/sotto-recognizer"
if [[ ! -x "$built/sotto-recognizer" || ! -d "$built/_internal" ]]; then
    echo "build-recognizer.sh: PyInstaller did not produce $built/sotto-recognizer" >&2
    exit 1
fi
/bin/bash "$mac_app_dir/scripts/check-recognizer-bundle.sh" "$built"
echo "==> Built $built"
