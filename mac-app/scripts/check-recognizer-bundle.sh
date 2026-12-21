#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

#
# Fail if the built recognizer folder carries something it must not ship.
#
#   - GPL or non-free native libraries: libx264, libx265 and the other GPL FFmpeg add-ons
#     (xvid, postproc, vidstab, rubberband, frei0r, fdk-aac), and any FFmpeg library at all
#     (libavcodec, libavformat, libavutil, libswresample, libswscale, libavfilter). The recognizer
#     decodes Opus through libopus alone, so PyAV and FFmpeg must not ride along.
#   - A missing libopus dylib, which would leave the recognizer unable to decode.
#   - The speech model. It is downloaded after the owner opts in and never rides in the bundle.
#   - A missing sotto-recognizer executable, which would mean the build produced the wrong folder.
#
# Usage: check-recognizer-bundle.sh RECOGNIZER_FOLDER
set -euo pipefail

PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export PATH

if [[ $# -ne 1 || ! -d "$1" ]]; then
    echo "usage: check-recognizer-bundle.sh RECOGNIZER_FOLDER" >&2
    exit 2
fi
bundle="$1"
failed=0

if [[ ! -x "$bundle/sotto-recognizer" ]]; then
    echo "check-recognizer-bundle.sh: $bundle has no executable sotto-recognizer" >&2
    failed=1
fi

if [[ -z "$(find "$bundle" \( -type f -o -type l \) -name 'libopus*.dylib' -print -quit)" ]]; then
    echo "check-recognizer-bundle.sh: $bundle has no libopus dylib" >&2
    failed=1
fi

while IFS= read -r file; do
    echo "check-recognizer-bundle.sh: forbidden GPL or non-free library in the bundle: $file" >&2
    failed=1
done < <(find "$bundle" \( -type f -o -type l \) \
    \( -iname '*x264*' -o -iname '*x265*' -o -iname '*xvid*' -o -iname '*postproc*' \
    -o -iname '*vidstab*' -o -iname '*rubberband*' -o -iname '*frei0r*' -o -iname '*fdk-aac*' \
    -o -iname '*fdk_aac*' -o -iname 'libav*' -o -iname 'libsw*' \))

while IFS= read -r file; do
    echo "check-recognizer-bundle.sh: the speech model must not be in the bundle: $file" >&2
    failed=1
done < <(find "$bundle" -type f \( -iname '*.onnx' -o -iname 'tokens.txt' -o -iname '*.tar.bz2' \))

exit "$failed"
