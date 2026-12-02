#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
#
# The sign phase of the Android release: align and sign the unsigned APK the build phase made.
#
# Usage: app/scripts/sign-apk.sh --sha256 <hex> <unsigned.apk> <signed-output.apk>
#        app/scripts/sign-apk.sh --allow-unhashed <unsigned.apk> <signed-output.apk>   (local use)
#        app/scripts/sign-apk.sh --check
#
# The APK build (gradle assembleRelease with no signingConfig, the wake model fetch) stays
# outside this script. This script runs only apksigner, zipalign, keytool and shasum plus the
# usual shell utilities, never gradle, python, npm or any build tool, so no dependency code
# runs next to the signing material.
#
# --sha256 is required for a release. The unsigned APK is copied into a private folder first, and
# the copy is hashed (before the signing environment is read; a mismatch exits non-zero) and
# aligned, so bytes swapped in after the check are never signed. The release pipeline passes the
# hash the build phase recorded. --allow-unhashed skips the check for a local run; a release
# workflow must never pass it.
#
# --check validates the signing setup (env keys, keystore, pass files, SDK tools, JDK 17)
# and exits, so the workflow can fail before a long build rather than after it.
#
# The private ops repo runs this as a separate job under a separate macOS user from the Gradle
# build, which is the only real boundary; signing in the same job as Gradle is not one. The signing
# material comes from ~/.config/sotto/release.env of the sign user (the workflow forwards it
# with `/bin/bash /abs/scripts/release-env.sh run KEYS -- /bin/bash /abs/app/scripts/sign-apk.sh ...`,
# both run by absolute path under a clean PATH, see mac-app/README.md):
#   SOTTO_ANDROID_KEYSTORE            path of the keystore (.jks)
#   SOTTO_ANDROID_KEY_ALIAS           key alias inside it
#   SOTTO_ANDROID_KEYSTORE_PASS_FILE  mode 600 file holding the keystore passphrase
#   SOTTO_ANDROID_KEY_PASS_FILE       optional mode 600 file for a separate key passphrase
#   SOTTO_ANDROID_BUILD_TOOLS         optional build-tools version (default: the pin below)
# Passphrases are read by apksigner from those files, never from the command line, the
# environment, or this script's output.
#
# Tools. PATH is fixed to the system directories. zipalign and apksigner come from ONE build-tools
# version, pinned below or named by SOTTO_ANDROID_BUILD_TOOLS (validated), never the newest
# directory that happens to exist. The SDK (ANDROID_HOME or ANDROID_SDK_ROOT) and the JDK
# (JAVA_HOME, else the system keytool) must be owned by the sign user and not writable by the
# build user, or the pin proves nothing; the ops repo should also pin the apksigner and zipalign
# hashes. On success the signing certificate SHA-256 is printed and, when GITHUB_STEP_SUMMARY is
# set, appended to the job summary.
set -euo pipefail

PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export PATH
# JVM and loader hooks a build step could have left in the environment.
unset JAVA_TOOL_OPTIONS _JAVA_OPTIONS JDK_JAVA_OPTIONS CLASSPATH BASH_ENV ENV
for hook in $(compgen -e | grep -E '^(DYLD_|LD_)' || true); do
    unset "$hook"
done

pinned_build_tools="35.0.0"

fail() {
    echo "error: $*" >&2
    exit 1
}

usage_line="usage: sign-apk.sh --sha256 <hex> <unsigned.apk> <signed-output.apk> | --allow-unhashed <unsigned.apk> <signed-output.apk> | --check"
check_only=0
expected_sha=""
allow_unhashed=0
if [[ "${1:-}" == "--check" && $# -eq 1 ]]; then
    check_only=1
else
    while [[ $# -gt 0 ]]; do
        case "$1" in
        --sha256)
            [[ $# -ge 2 ]] || fail "$usage_line"
            expected_sha="$2"
            shift 2
            [[ "$expected_sha" =~ ^[0-9a-f]{64}$ ]] || fail "--sha256 must be 64 lowercase hex characters"
            ;;
        --allow-unhashed)
            allow_unhashed=1
            shift
            ;;
        *) break ;;
        esac
    done
    [[ $# -eq 2 ]] || fail "$usage_line"
    unsigned="$1"
    output="$2"
    if [[ -z "$expected_sha" && "$allow_unhashed" -ne 1 ]]; then
        fail "--sha256 is required (pass the hash the build phase recorded). --allow-unhashed is for local runs only."
    fi
    [[ -f "$unsigned" ]] || fail "unsigned APK not found: $unsigned"
    # Copy first, then hash and use only the copy, so a swap after the check changes nothing.
    work="$(mktemp -d)"
    trap 'rm -rf "$work"' EXIT
    cp "$unsigned" "$work/unsigned.apk"
    if [[ -n "$expected_sha" ]]; then
        actual_sha="$(shasum -a 256 "$work/unsigned.apk" | cut -d' ' -f1)"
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

# The pinned build-tools version under the SDK.
sdk=""
for candidate in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}"; do
    if [[ -n "$candidate" && -d "$candidate/build-tools" ]]; then
        sdk="$candidate"
        break
    fi
done
[[ -n "$sdk" ]] || fail "no Android SDK build-tools found. Set ANDROID_HOME or ANDROID_SDK_ROOT to an SDK that has build-tools/ (install with sdkmanager \"build-tools;$pinned_build_tools\")."
build_tools_version="${SOTTO_ANDROID_BUILD_TOOLS:-$pinned_build_tools}"
[[ "$build_tools_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc[0-9]+)?$ ]] || fail "SOTTO_ANDROID_BUILD_TOOLS must look like 35.0.0, got: $build_tools_version"
build_tools="$sdk/build-tools/$build_tools_version"
[[ -d "$build_tools" && ! -L "$build_tools" ]] || fail "build-tools $build_tools_version is not installed under $sdk/build-tools (install with sdkmanager \"build-tools;$build_tools_version\")."
zipalign="$build_tools/zipalign"
apksigner="$build_tools/apksigner"
[[ -x "$zipalign" ]] || fail "zipalign missing from $build_tools"
[[ -x "$apksigner" ]] || fail "apksigner missing from $build_tools"
# keytool ships with the JDK that apksigner runs on; -J passes the flag to its JVM.
if [[ -n "${JAVA_HOME:-}" ]]; then
    keytool_bin="$JAVA_HOME/bin/keytool"
    [[ -x "$keytool_bin" ]] || fail "JAVA_HOME has no bin/keytool: $JAVA_HOME"
else
    keytool_bin="/usr/bin/keytool"
fi
java_out="$("$keytool_bin" -J-version 2>&1)" || fail "no working JDK (apksigner needs one; set JAVA_HOME in ~/.config/sotto/release.env)."

if [[ "$check_only" -eq 1 ]]; then
    major="$(printf '%s\n' "$java_out" | sed -nE 's/.*version "([0-9]+).*/\1/p' | head -n 1)"
    [[ "$major" == "17" ]] || fail "the release build needs JDK 17, found ${major:-an unreadable java version}. Set JAVA_HOME to a JDK 17 in ~/.config/sotto/release.env."
    echo "Signing setup OK (build-tools: $build_tools)"
    exit 0
fi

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

"$zipalign" "${align_flags[@]}" 4 "$work/unsigned.apk" "$work/aligned.apk"

sign_args=(sign --ks "$keystore" --ks-key-alias "$alias_name" --ks-pass "file:$store_pass_file")
if [[ -n "$key_pass_file" ]]; then
    sign_args+=(--key-pass "file:$key_pass_file")
fi
sign_args+=(--out "$work/signed.apk" "$work/aligned.apk")
"$apksigner" "${sign_args[@]}"

"$zipalign" "${check_flags[@]}" 4 "$work/signed.apk" >/dev/null || fail "signed APK is not aligned"
verify_out="$("$apksigner" verify --verbose --print-certs "$work/signed.apk")"
echo "$verify_out"

# apksigner prints the certificate digest as "Signer #1 certificate SHA-256 digest: <hex>" when only
# the v1 scheme is reported, and as "V3.0 Signer: certificate SHA-256 digest: <hex>" (one line per
# scheme, v2 and v3 and later) in newer build-tools. Read every such line and require one distinct
# 64-hex value, so two different signing certificates are an error, never a silent first match.
shas="$(printf '%s\n' "$verify_out" | sed -nE 's/^(Signer #1|V[0-9.]+ Signer:?) certificate SHA-256 digest: ([0-9a-f]{64})$/\2/p' | sort -u)"
[[ -n "$shas" ]] || fail "could not read the signing certificate SHA-256 from apksigner output"
[[ "$(printf '%s\n' "$shas" | wc -l | tr -d ' ')" == 1 ]] || fail "apksigner reported more than one signing certificate SHA-256"
sha="$shas"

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
