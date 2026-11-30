#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# The sign phase of the Android release: align and sign the unsigned APK the build phase made.
#
# Usage: app/scripts/sign-apk.sh [--sha256 <hex>] <unsigned.apk> <signed-output.apk>
#        app/scripts/sign-apk.sh --check
#
# The APK build (gradle assembleRelease with no signingConfig, the wake model fetch) stays
# outside this script. This script runs only apksigner, zipalign, keytool and shasum plus the
# usual shell utilities, never gradle, python, npm or any build tool, so no dependency code
# runs next to the signing material. With --sha256 the unsigned APK's hash is verified first,
# before the signing environment is read, and a mismatch exits non-zero. The release pipeline
# always passes it, with the hash the build phase recorded.
#
# --check validates the signing setup (env keys, keystore, pass files, SDK tools, JDK 17)
# and exits, so the workflow can fail before a long build rather than after it.
#
# The boundary is the sign phase itself: it is the only phase that reads the signing files, and
# the pipeline runs it as a separate job under a separate macOS user from the build. The signing
# material comes from ~/.config/sotto/release.env of that user (the release workflow forwards it):
#   SOTTO_ANDROID_KEYSTORE            path of the keystore (.jks)
#   SOTTO_ANDROID_KEY_ALIAS           key alias inside it
#   SOTTO_ANDROID_KEYSTORE_PASS_FILE  mode 600 file holding the keystore passphrase
#   SOTTO_ANDROID_KEY_PASS_FILE       optional mode 600 file for a separate key passphrase
# Passphrases are read by apksigner from those files, never from the command line, the
# environment, or this script's output.
#
# zipalign and apksigner come from the newest stable build-tools under ANDROID_HOME or
# ANDROID_SDK_ROOT (a preview is used only when no stable version is installed). On success the signing certificate SHA-256 is printed and, when
# GITHUB_STEP_SUMMARY is set, appended to the job summary.
set -euo pipefail

fail() {
    echo "error: $*" >&2
    exit 1
}

check_only=0
expected_sha=""
if [[ "${1:-}" == "--check" && $# -eq 1 ]]; then
    check_only=1
else
    if [[ "${1:-}" == "--sha256" ]]; then
        [[ $# -ge 2 ]] || fail "usage: sign-apk.sh [--sha256 <hex>] <unsigned.apk> <signed-output.apk> | --check"
        expected_sha="$2"
        shift 2
        [[ "$expected_sha" =~ ^[0-9a-f]{64}$ ]] || fail "--sha256 must be 64 lowercase hex characters"
    fi
    [[ $# -eq 2 ]] || fail "usage: sign-apk.sh [--sha256 <hex>] <unsigned.apk> <signed-output.apk> | --check"
    unsigned="$1"
    output="$2"
    [[ -f "$unsigned" ]] || fail "unsigned APK not found: $unsigned"
    if [[ -n "$expected_sha" ]]; then
        actual_sha="$(shasum -a 256 "$unsigned" | cut -d' ' -f1)"
        [[ "$actual_sha" == "$expected_sha" ]] || fail "sha256 mismatch for $unsigned (expected $expected_sha, got $actual_sha)"
    fi
fi

# Every required key must be set. Say which one and where it belongs.
for key in SOTTO_ANDROID_KEYSTORE SOTTO_ANDROID_KEY_ALIAS SOTTO_ANDROID_KEYSTORE_PASS_FILE; do
    if [[ -z "${!key:-}" ]]; then
        fail "$key is not set. Add it to ~/.config/sotto/release.env on the release runner (see the Android release section of mac-app/README.md)."
    fi
done

keystore="$SOTTO_ANDROID_KEYSTORE"
alias_name="$SOTTO_ANDROID_KEY_ALIAS"
store_pass_file="$SOTTO_ANDROID_KEYSTORE_PASS_FILE"
key_pass_file="${SOTTO_ANDROID_KEY_PASS_FILE:-}"

[[ -f "$keystore" ]] || fail "keystore not found at SOTTO_ANDROID_KEYSTORE: $keystore. Create it with keytool (see mac-app/README.md)."

# GNU stat first: on Linux `stat -f` means --file-system and prints filesystem info to stdout.
# BSD stat rejects -c and prints nothing to stdout, so the fallback is clean.
mode_of() {
    stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1"
}

check_pass_file() {
    local name="$1" path="$2"
    [[ ! -L "$path" ]] || fail "$name ($path) is a symlink. Point it at the real file, not a link."
    [[ -f "$path" ]] || fail "$name does not point at a file: $path"
    local mode
    mode="$(mode_of "$path")"
    if [[ "$mode" != "600" ]]; then
        fail "$name ($path) has mode $mode, expected 600. Run: chmod 600 \"$path\""
    fi
}

check_pass_file SOTTO_ANDROID_KEYSTORE_PASS_FILE "$store_pass_file"
if [[ -n "$key_pass_file" ]]; then
    check_pass_file SOTTO_ANDROID_KEY_PASS_FILE "$key_pass_file"
fi

# Newest build-tools directory under the SDK.
sdk=""
for candidate in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}"; do
    if [[ -n "$candidate" && -d "$candidate/build-tools" ]]; then
        sdk="$candidate"
        break
    fi
done
[[ -n "$sdk" ]] || fail "no Android SDK build-tools found. Set ANDROID_HOME or ANDROID_SDK_ROOT to an SDK that has build-tools/ (install with sdkmanager \"build-tools;35.0.0\")."
# Newest stable build-tools. sort -V puts "35.0.0-rc1" after "35.0.0", so previews are only used
# when no stable version is installed.
versions="$(find "$sdk/build-tools" -mindepth 1 -maxdepth 1 -type d -exec basename {} \; | sort -V)"
stable="$(printf '%s\n' "$versions" | grep -Ev -- '-(rc|preview|alpha|beta)' | tail -n 1 || true)"
newest="${stable:-$(printf '%s\n' "$versions" | tail -n 1)}"
[[ -n "$newest" ]] || fail "$sdk/build-tools is empty. Install build-tools with sdkmanager \"build-tools;35.0.0\"."
build_tools="$sdk/build-tools/$newest"
zipalign="$build_tools/zipalign"
apksigner="$build_tools/apksigner"
[[ -x "$zipalign" ]] || fail "zipalign missing from $build_tools"
[[ -x "$apksigner" ]] || fail "apksigner missing from $build_tools"
# keytool ships with the JDK that apksigner runs on; -J passes the flag to its JVM.
java_out="$(keytool -J-version 2>&1)" || fail "no working JDK (apksigner needs one; set JAVA_HOME in ~/.config/sotto/release.env or put its bin on PATH)."

if [[ "$check_only" -eq 1 ]]; then
    major="$(printf '%s\n' "$java_out" | sed -nE 's/.*version "([0-9]+).*/\1/p' | head -n 1)"
    [[ "$major" == "17" ]] || fail "the release build needs JDK 17, found ${major:-an unreadable java version}. Set JAVA_HOME to a JDK 17 in ~/.config/sotto/release.env."
    echo "Signing setup OK (build-tools: $build_tools)"
    exit 0
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# 16 KB page alignment for native libraries where this zipalign supports it.
align_flags=(-f -p)
check_flags=(-c -p)
# zipalign with no arguments exits nonzero, so capture its usage first: a pipe into grep would
# fail under pipefail even when the flag is listed.
usage="$("$zipalign" 2>&1 || true)"
if [[ "$usage" == *'-P <pagesize_kb>'* ]]; then
    align_flags=(-f -P 16)
    check_flags=(-c -P 16)
fi

"$zipalign" "${align_flags[@]}" 4 "$unsigned" "$work/aligned.apk"

sign_args=(sign --ks "$keystore" --ks-key-alias "$alias_name" --ks-pass "file:$store_pass_file")
if [[ -n "$key_pass_file" ]]; then
    sign_args+=(--key-pass "file:$key_pass_file")
fi
sign_args+=(--out "$work/signed.apk" "$work/aligned.apk")
"$apksigner" "${sign_args[@]}"

"$zipalign" "${check_flags[@]}" 4 "$work/signed.apk" >/dev/null || fail "signed APK is not aligned"
verify_out="$("$apksigner" verify --verbose --print-certs "$work/signed.apk")"
echo "$verify_out"

sha="$(printf '%s\n' "$verify_out" | sed -n 's/^Signer #1 certificate SHA-256 digest: //p' | head -n 1)"
[[ -n "$sha" ]] || fail "could not read the signing certificate SHA-256 from apksigner output"

mkdir -p "$(dirname "$output")"
mv "$work/signed.apk" "$output"

echo "Signed $output"
echo "Signing certificate SHA-256: $sha"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    {
        echo "### Android release APK"
        echo ""
        echo "- File: \`$(basename "$output")\`"
        echo "- Signing certificate SHA-256: \`$sha\`"
    } >> "$GITHUB_STEP_SUMMARY"
fi
