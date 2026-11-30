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
# The app icon is the committed brand asset Resources/AppIcon.icns (the commissioned logo,
# regenerated from brand/sotto-icon.svg by brand/build-icons.sh), copied into
# Contents/Resources/AppIcon.icns, which CFBundleIconFile names.
#
# Bundled service helpers. The supervisor resolves each service executable inside the
# bundle first (Contents/Resources/sotto-orchestrator for the orchestrator, then
# Contents/MacOS), then the standard package-manager and system locations, never PATH (see ProcessServiceRunner). This script stages the helpers it
# can build reproducibly:
#   - the Rust iroh sidecar (sotto-sidecar), built from ../../sidecar with cargo.
#   - the orchestrator (sotto-orchestrator), a PyInstaller onedir folder built by
#     build-orchestrator.sh and staged at Contents/Resources/sotto-orchestrator/, which the
#     supervisor resolves ahead of Contents/MacOS. SOTTO_ORCHESTRATOR_BIN overrides it.
# Ollama is not vendored: it is a large, separately-pinned third party binary the
# runner resolves from its standard install location (/opt/homebrew/bin, /usr/local/bin)
# or from an install path an installer provisions. The Mac speech services (Kokoro,
# whisper) are optional (on-device STT/TTS is canonical, #242) and are not staged here;
# their absence is not an unhealthy state.
#
# Distribution signing and notarization. Set SOTTO_CODESIGN_IDENTITY to a Developer ID
# Application identity to sign with the hardened runtime. To also notarize (Apple scans
# the build so Gatekeeper allows it off this Mac), set the three SOTTO_NOTARY_* App Store
# Connect API credentials; the script then submits to Apple, staples the ticket to both
# the app and the .dmg, and re-verifies with codesign and spctl. Both steps are optional
# and credentialed: a plain build ad-hoc signs and skips them (see ../README.md for the
# one-time Apple-account setup). Credentials come from the environment, never the repo.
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
#   SOTTO_NOTARY_KEY          Path to the App Store Connect API .p8 key file. Set the
#   SOTTO_NOTARY_KEY_ID       three SOTTO_NOTARY_* together to notarize + staple after
#   SOTTO_NOTARY_ISSUER       signing; omit all three to sign without notarizing.
#   SOTTO_UPDATE_FEED_URL     HTTPS appcast URL stamped into Info.plist (optional).
#   SOTTO_UPDATE_PUBLIC_KEY   base64 Ed25519 public key releases are signed with
#                             (optional, required together with the feed URL).
#   SOTTO_ORCHESTRATOR_BIN   Dev override: a prebuilt orchestrator binary (staged in
#                            Contents/MacOS) or folder (staged in Contents/Resources)
#                            used instead of building one (default: unset, build).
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

# The orchestrator. By default it is built here as a self-contained PyInstaller onedir
# folder and staged whole at Contents/Resources/sotto-orchestrator/, signed inside out by
# stage-orchestrator.sh. A failed build fails the package. SOTTO_ORCHESTRATOR_BIN is a dev
# override naming a prebuilt single binary or folder, staged instead of building.
orchestrator_bin="${SOTTO_ORCHESTRATOR_BIN:-}"
if [[ -n "$orchestrator_bin" ]]; then
    echo "==> Using the SOTTO_ORCHESTRATOR_BIN override: $orchestrator_bin (not building)"
    orchestrator_source="$orchestrator_bin"
else
    echo "==> Building the orchestrator (PyInstaller onedir)"
    orchestrator_build_dir="$dist_dir/orchestrator-build"
    "$mac_app_dir/scripts/build-orchestrator.sh" "$orchestrator_build_dir"
    orchestrator_source="$orchestrator_build_dir/sotto-orchestrator"
fi
orchestrator_entitlements="$mac_app_dir/Signing/orchestrator.entitlements"
# Staged and signed in one step, before the sidecar and the outer bundle are signed below.
SOTTO_CODESIGN_IDENTITY="$identity" "$mac_app_dir/scripts/stage-orchestrator.sh" \
    "$orchestrator_source" "$contents_dir" "$orchestrator_entitlements"

# The app icon (Dock + Finder). CFBundleIconFile in the rendered plist names AppIcon, so
# the .icns must land at Contents/Resources/AppIcon.icns. It is a committed build asset
# regenerated from brand/sotto-icon.svg by brand/build-icons.sh (the commissioned logo).
icon_src="Resources/AppIcon.icns"
if [[ -f "$icon_src" ]]; then
    cp "$icon_src" "$contents_dir/Resources/AppIcon.icns"
else
    echo "package.sh: WARNING: $icon_src missing; bundle will use the generic icon" >&2
fi

# Packaged Sotto Evaluation baselines (#379). These are committed reference reports
# generated on the reference host (docs/benchmarks/model-tiers.md, "Sotto Evaluation
# baselines"), one per measured model. They ship at Contents/Resources/EvalBaselines
# so PackagedBaselines.swift can read them with no network and no live model. The suite
# version is derived from orchestrator.eval.baseline.SUITE_VERSION (best-effort, via uv)
# so the two cannot drift silently; a packaging box with no uv/orchestrator env falls back
# to the last-known "v1" rather than failing the whole package build over baseline staging.
orchestrator_dir="$mac_app_dir/../server/orchestrator"
eval_suite_version="$(
    cd "$orchestrator_dir" 2>/dev/null \
        && uv run python -c 'from orchestrator.eval.baseline import SUITE_VERSION; print(SUITE_VERSION)' 2>/dev/null
)"
if [[ -z "$eval_suite_version" ]]; then
    echo "==> Could not derive eval suite version from orchestrator.eval.baseline; falling back to v1"
    eval_suite_version="v1"
fi
eval_baselines_src="$mac_app_dir/../server/orchestrator/eval/baselines/$eval_suite_version"
eval_baselines_dest="$contents_dir/Resources/EvalBaselines"
mkdir -p "$eval_baselines_dest"
staged_baselines=0
if [[ -d "$eval_baselines_src" ]]; then
    for baseline_file in "$eval_baselines_src"/*.json; do
        [[ -e "$baseline_file" ]] || continue
        cp "$baseline_file" "$eval_baselines_dest/"
        staged_baselines=$((staged_baselines + 1))
    done
fi
echo "==> $staged_baselines eval baselines staged"

# The orchestrator's evaluation data (#418): the packaged cross-model comparison it reads
# to name the recommended model and give each installed model its verdict. A packaged
# orchestrator is not a source checkout, so it cannot find eval/ beside its own code; the
# supervisor points SOTTO_EVAL_DATA_DIR at Contents/Resources/EvalData
# (ServiceSpec.evalDataDirectoryName), laid out as comparison/<suite>/comparison.json, the
# layout the orchestrator reads. Only comparison.json is read at runtime: models.json is an
# input to building it, and the baselines above are read by the app, not the orchestrator.
# A bundle without it would show every model as not evaluated, so its absence fails the build.
eval_data_dest="$contents_dir/Resources/EvalData"
eval_comparison_src="$orchestrator_dir/eval/comparison/$eval_suite_version/comparison.json"
if [[ ! -f "$eval_comparison_src" ]]; then
    echo "package.sh: missing $eval_comparison_src; the bundle would have no recommended model" >&2
    exit 1
fi
mkdir -p "$eval_data_dest/comparison/$eval_suite_version"
cp "$eval_comparison_src" "$eval_data_dest/comparison/$eval_suite_version/comparison.json"
echo "==> Eval comparison staged at $eval_data_dest"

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
# The orchestrator was already signed inside out by stage-orchestrator.sh (it alone gets
# Signing/orchestrator.entitlements); only the sidecar is signed here.
for helper in "${staged_helpers[@]}"; do
    codesign "${codesign_args[@]}" "$helper"
done
codesign "${codesign_args[@]}" "$app_dir"

# Notarization. Apple must scan and approve a Developer-ID build or Gatekeeper
# blocks it on a Mac that never opted the developer in. It runs only when signed
# for distribution AND the App Store Connect API credentials are present, so a
# local ad-hoc build (the default) and a signed-but-uncredentialed build both
# still complete, they just skip this step. Credentials come from the
# environment, never the repo (config-and-secrets.md, mac-app/README.md).
notary_key="${SOTTO_NOTARY_KEY:-}"
notary_key_id="${SOTTO_NOTARY_KEY_ID:-}"
notary_issuer="${SOTTO_NOTARY_ISSUER:-}"
have_notary_creds=false
if [[ -n "$notary_key" && -n "$notary_key_id" && -n "$notary_issuer" ]]; then
    have_notary_creds=true
elif [[ -n "$notary_key$notary_key_id$notary_issuer" ]]; then
    echo "package.sh: set SOTTO_NOTARY_KEY, SOTTO_NOTARY_KEY_ID, and SOTTO_NOTARY_ISSUER together" >&2
    exit 1
fi

if [[ "$identity" != "-" && "$have_notary_creds" == true ]]; then
    if [[ ! -f "$notary_key" ]]; then
        echo "package.sh: SOTTO_NOTARY_KEY does not point at a file: $notary_key" >&2
        exit 1
    fi
    notary_args=(--key "$notary_key" --key-id "$notary_key_id" --issuer "$notary_issuer")

    # Staple the app first, so the copy inside the .dmg carries its own notarization
    # ticket and launches on a clean, offline Mac. notarytool takes a zip of the app.
    echo "==> Notarizing the app bundle (this uploads to Apple and waits)"
    app_zip="$dist_dir/$app_base-app.zip"
    rm -f "$app_zip"
    ditto -c -k --keepParent "$app_dir" "$app_zip"
    xcrun notarytool submit "$app_zip" "${notary_args[@]}" --wait
    rm -f "$app_zip"
    xcrun stapler staple "$app_dir"
fi

echo "==> Building $dmg_path"
rm -f "$dmg_path"
hdiutil create -quiet -volname "$app_base" -srcfolder "$app_dir" -ov -format UDZO "$dmg_path"

if [[ "$identity" != "-" && "$have_notary_creds" == true ]]; then
    # Sign, then notarize and staple the .dmg too, so the downloaded disk image
    # itself passes Gatekeeper before it is ever opened.
    echo "==> Notarizing the .dmg"
    codesign --force --timestamp --sign "$identity" "$dmg_path"
    xcrun notarytool submit "$dmg_path" "${notary_args[@]}" --wait
    xcrun stapler staple "$dmg_path"

    echo "==> Verifying the signed, notarized build"
    codesign --verify --deep --strict --verbose=2 "$app_dir"
    # Gatekeeper's own assessment of the launchable app and the disk image.
    spctl --assess --type execute --verbose=4 "$app_dir"
    spctl --assess --type open --context context:primary-signature --verbose=4 "$dmg_path"
elif [[ "$identity" != "-" ]]; then
    echo "==> Signed for distribution but NOT notarized"
    echo "    Set SOTTO_NOTARY_KEY / SOTTO_NOTARY_KEY_ID / SOTTO_NOTARY_ISSUER to notarize."
    echo "    An un-notarized Developer ID build is blocked by Gatekeeper off this Mac."
fi

echo "==> Done"
echo "    app: $mac_app_dir/$app_dir"
echo "    dmg: $mac_app_dir/$dmg_path"
