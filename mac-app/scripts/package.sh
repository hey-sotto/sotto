#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Package the SOTTO macOS supervisor into a distributable .app bundle and .dmg.
#
# Builds the SwiftPM package in release configuration, assembles
# mac-app/dist/Sotto.app around the SottoMenuBar binary with an Info.plist rendered by
# the sotto-package helper, ad-hoc signs it so it launches locally, and wraps it in a
# compressed mac-app/dist/Sotto-<version>.dmg. The bundle and executable names come
# from the Packaging library (via sotto-package), so nothing here duplicates the
# bundle identity.
#
# Distribution signing and notarization are a separate, credentialed step that this
# script does not run (they need an Apple Developer ID and secrets, and notarization
# uploads the bundle to Apple). To sign for distribution, set SOTTO_CODESIGN_IDENTITY
# to a Developer ID Application identity; then notarize and staple by hand as described
# in ../README.md.
#
# Usage:
#   ./scripts/package.sh
#
# Environment:
#   SOTTO_CODESIGN_IDENTITY  Developer ID to sign with (default: ad-hoc "-").
set -euo pipefail

mac_app_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$mac_app_dir"

version="$(tr -d '[:space:]' <../VERSION)"
if [[ -z "$version" ]]; then
    echo "package.sh: could not read version from ../VERSION" >&2
    exit 1
fi

dist_dir="dist"
identity="${SOTTO_CODESIGN_IDENTITY:--}"

echo "==> Building release binaries (v$version)"
swift build --configuration release

release_dir="$(swift build --configuration release --show-bin-path)"
packager="$release_dir/sotto-package"
if [[ ! -x "$packager" ]]; then
    echo "package.sh: missing build artifact $packager" >&2
    exit 1
fi

# Names are single-sourced in the Packaging library so the copied binary, the bundle
# directory, and CFBundleExecutable stay in lockstep.
executable="$("$packager" executable-name)"
app_bundle="$("$packager" app-name)" # e.g. Sotto.app
app_base="${app_bundle%.app}"        # e.g. Sotto

release_bin="$release_dir/$executable"
if [[ ! -x "$release_bin" ]]; then
    echo "package.sh: missing build artifact $release_bin" >&2
    exit 1
fi

app_dir="$dist_dir/$app_bundle"
contents_dir="$app_dir/Contents"
dmg_path="$dist_dir/$app_base-$version.dmg"

echo "==> Assembling $app_dir"
rm -rf "$app_dir"
mkdir -p "$contents_dir/MacOS" "$contents_dir/Resources"
cp "$release_bin" "$contents_dir/MacOS/$executable"
"$packager" info-plist --version "$version" >"$contents_dir/Info.plist"
plutil -lint "$contents_dir/Info.plist" >/dev/null

# The app icon (Dock + Finder). CFBundleIconFile in the rendered plist names AppIcon, so
# the .icns must land at Contents/Resources/AppIcon.icns. It is a committed build asset
# regenerated from brand/sotto-icon.svg by brand/build-icons.sh.
icon_src="Resources/AppIcon.icns"
if [[ -f "$icon_src" ]]; then
    cp "$icon_src" "$contents_dir/Resources/AppIcon.icns"
else
    echo "package.sh: WARNING: $icon_src missing; bundle will use the generic icon" >&2
fi

if [[ "$identity" == "-" ]]; then
    echo "==> Ad-hoc signing (set SOTTO_CODESIGN_IDENTITY to sign for distribution)"
    codesign --force --sign - "$app_dir"
else
    echo "==> Signing with Developer ID: $identity"
    codesign --force --options runtime --timestamp --sign "$identity" "$app_dir"
fi

echo "==> Building $dmg_path"
rm -f "$dmg_path"
hdiutil create -quiet -volname "$app_base" -srcfolder "$app_dir" -ov -format UDZO "$dmg_path"

echo "==> Done"
echo "    app: $mac_app_dir/$app_dir"
echo "    dmg: $mac_app_dir/$dmg_path"
