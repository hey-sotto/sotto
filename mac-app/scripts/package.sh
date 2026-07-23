#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

#
# Package the SOTTO macOS supervisor into a distributable .app bundle and .dmg.
#
# Builds the SwiftPM package in release configuration, assembles
# mac-app/dist/Sotto.app around the SottoMenuBar binary with an Info.plist rendered by
# the sotto-package helper, renders the app icon, stages the native service helpers the
# supervisor launches into Contents/MacOS, ad-hoc signs it so it launches locally, and
# wraps it in a compressed mac-app/dist/Sotto-<version>.dmg. The bundle and executable
# names come from the Packaging library (via sotto-package), so nothing here duplicates
# the bundle identity.
#
# The app icon is generated, not committed: sotto-package renders the Sotto waveform
# mark (Packaging/AppIcon.swift) into a .iconset of every macOS slot and iconutil turns
# that into Contents/Resources/Sotto.icns, which CFBundleIconFile names.
#
# Bundled service helpers. The supervisor resolves each service executable inside the
# bundle first (Contents/MacOS), then the standard package-manager and system
# locations, never PATH (see ProcessServiceRunner). This script stages the helpers it
# can build reproducibly:
#   - the Rust iroh sidecar (sotto-sidecar), built from ../../sidecar with cargo.
#   - the orchestrator (sotto-orchestrator), copied from SOTTO_ORCHESTRATOR_BIN when
#     set (a self-contained build produced separately, for example with PyInstaller).
# Ollama is not vendored: it is a large, separately-pinned third party binary the
# runner resolves from its standard install location (/opt/homebrew/bin, /usr/local/bin)
# or from an install path an installer provisions. The Mac speech services (Kokoro,
# whisper) are optional (on-device STT/TTS is canonical, #242) and are not staged here;
# their absence is not an unhealthy state.
#
# Distribution signing and notarization are a separate, credentialed step that this
# script does not run (they need an Apple Developer ID and secrets, and notarization
# uploads the bundle to Apple). To sign for distribution, set SOTTO_CODESIGN_IDENTITY
# to a Developer ID Application identity; then notarize and staple by hand as described
# in ../README.md.
#
# Self-update: the built app checks for releases only when this script is given both a
# feed URL and the matching Ed25519 public key. Neither is committed, and a build made
# without them has no updater at all (the Settings pane says so), which is the right
# answer for a local build and for a fork that publishes its own releases.
#
# Usage:
#   ./scripts/package.sh
#
# Environment:
#   SOTTO_CODESIGN_IDENTITY   Developer ID to sign with (default: ad-hoc "-").
#   SOTTO_UPDATE_FEED_URL     HTTPS appcast URL stamped into Info.plist (optional).
#   SOTTO_UPDATE_PUBLIC_KEY   base64 Ed25519 public key releases are signed with
#                             (optional, required together with the feed URL).
#   SOTTO_ORCHESTRATOR_BIN   Path to a prebuilt, self-contained orchestrator binary to
#                            stage as sotto-orchestrator (default: unset, not staged).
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
update_feed="${SOTTO_UPDATE_FEED_URL:-}"
update_key="${SOTTO_UPDATE_PUBLIC_KEY:-}"

if [[ -n "$update_feed" && -z "$update_key" ]] || [[ -z "$update_feed" && -n "$update_key" ]]; then
    echo "package.sh: set SOTTO_UPDATE_FEED_URL and SOTTO_UPDATE_PUBLIC_KEY together" >&2
    exit 1
fi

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
plist_args=(info-plist --version "$version")
if [[ -n "$update_feed" ]]; then
    echo "==> Stamping the update feed: $update_feed"
    plist_args+=(--update-feed "$update_feed" --update-key "$update_key")
else
    echo "==> No update feed configured; this build will not check for updates"
fi
"$packager" "${plist_args[@]}" >"$contents_dir/Info.plist"
plutil -lint "$contents_dir/Info.plist" >/dev/null

echo "==> Rendering the app icon"
iconset_dir="$dist_dir/$("$packager" iconset-name)" # e.g. dist/Sotto.iconset
rm -rf "$iconset_dir"
"$packager" iconset --output "$iconset_dir"
iconutil --convert icns "$iconset_dir" --output "$contents_dir/Resources/$("$packager" icon-file)"
rm -rf "$iconset_dir"

# Stage the native service helpers the supervisor launches by name, so a distributed
# .app resolves them inside the bundle instead of failing with executableNotFound. Each
# staged helper is recorded so it can be signed bottom-up below.
staged_helpers=()

echo "==> Building and staging the iroh sidecar (sotto-sidecar)"
sidecar_dir="$mac_app_dir/../sidecar"
cargo build --release --manifest-path "$sidecar_dir/Cargo.toml"
sidecar_bin="$sidecar_dir/target/release/sotto-sidecar"
if [[ ! -x "$sidecar_bin" ]]; then
    echo "package.sh: missing sidecar build artifact $sidecar_bin" >&2
    exit 1
fi
cp "$sidecar_bin" "$contents_dir/MacOS/sotto-sidecar"
staged_helpers+=("$contents_dir/MacOS/sotto-sidecar")

orchestrator_bin="${SOTTO_ORCHESTRATOR_BIN:-}"
if [[ -n "$orchestrator_bin" ]]; then
    if [[ ! -x "$orchestrator_bin" ]]; then
        echo "package.sh: SOTTO_ORCHESTRATOR_BIN is not an executable file: $orchestrator_bin" >&2
        exit 1
    fi
    echo "==> Staging the orchestrator (sotto-orchestrator) from $orchestrator_bin"
    cp "$orchestrator_bin" "$contents_dir/MacOS/sotto-orchestrator"
    staged_helpers+=("$contents_dir/MacOS/sotto-orchestrator")
else
    echo "==> Skipping orchestrator staging (set SOTTO_ORCHESTRATOR_BIN to bundle it)"
    echo "    The supervisor will resolve sotto-orchestrator from an install path instead."
fi

# Sign bottom-up: the nested helpers first, then the outer bundle. codesign does not
# recurse into non-main executables in Contents/MacOS, so an unsigned staged helper
# would leave the bundle failing --deep verification and Apple notarization.
codesign_args=(--force)
if [[ "$identity" == "-" ]]; then
    echo "==> Ad-hoc signing (set SOTTO_CODESIGN_IDENTITY to sign for distribution)"
    codesign_args+=(--sign -)
else
    echo "==> Signing with Developer ID: $identity"
    codesign_args+=(--options runtime --timestamp --sign "$identity")
fi
for helper in "${staged_helpers[@]}"; do
    codesign "${codesign_args[@]}" "$helper"
done
codesign "${codesign_args[@]}" "$app_dir"

echo "==> Building $dmg_path"
rm -f "$dmg_path"
hdiutil create -quiet -volname "$app_base" -srcfolder "$app_dir" -ov -format UDZO "$dmg_path"

echo "==> Done"
echo "    app: $mac_app_dir/$app_dir"
echo "    dmg: $mac_app_dir/$dmg_path"
