#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Regenerate the raster brand assets from the committed vector sources.
#
# The vector sources in this directory are the single source of truth for the logo.
# This script derives the platform raster outputs from them:
#   - mac-app/Resources/AppIcon.icns   (the macOS Dock/Finder icon; from sotto-icon.svg)
#   - docs/favicon.svg / favicon-16.png / favicon-32.png / apple-touch-icon.png
#
# The Android launcher (app/.../ic_launcher_foreground.xml + ic_launcher_monochrome.xml)
# and the inline <symbol id="sotto-mark"> in docs/index.html are hand-maintained
# VectorDrawable / SVG translations of sotto-mark.svg; they are not raster and are not
# regenerated here. Keep them in sync by eye if the mark geometry ever changes.
#
# Requirements (macOS): rsvg-convert (brew install librsvg) and iconutil (Xcode tools).
#
# Usage:
#   brand/build-icons.sh
set -euo pipefail

brand_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$brand_dir/.." && pwd)"
cd "$repo_root"

command -v rsvg-convert >/dev/null || { echo "build-icons: rsvg-convert not found (brew install librsvg)" >&2; exit 1; }
command -v iconutil >/dev/null || { echo "build-icons: iconutil not found (needs macOS)" >&2; exit 1; }

echo "==> macOS AppIcon.icns"
iconset="$(mktemp -d)/AppIcon.iconset"
mkdir -p "$iconset"
# The named sizes an .iconset requires (base and @2x variants).
for spec in 16:icon_16x16 32:icon_16x16@2x 32:icon_32x32 64:icon_32x32@2x \
            128:icon_128x128 256:icon_128x128@2x 256:icon_256x256 512:icon_256x256@2x \
            512:icon_512x512 1024:icon_512x512@2x; do
    px="${spec%%:*}"; name="${spec##*:}"
    rsvg-convert -w "$px" -h "$px" brand/sotto-icon.svg -o "$iconset/$name.png"
done
mkdir -p mac-app/Resources
iconutil -c icns "$iconset" -o mac-app/Resources/AppIcon.icns

echo "==> docs favicons"
cp brand/sotto-icon.svg docs/favicon.svg
rsvg-convert -w 32 -h 32 docs/favicon.svg -o docs/favicon-32.png
rsvg-convert -w 16 -h 16 docs/favicon.svg -o docs/favicon-16.png
# apple-touch is full-bleed (iOS rounds it itself), so render the un-rounded icon variant.
tmp_touch="$(mktemp).svg"
sed 's/rx="[0-9]*" ry="[0-9]*"/rx="0" ry="0"/' brand/sotto-icon.svg >"$tmp_touch"
rsvg-convert -w 180 -h 180 "$tmp_touch" -o docs/apple-touch-icon.png

echo "==> Done"
