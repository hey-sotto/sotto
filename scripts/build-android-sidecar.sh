#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Cross-compile the iroh dial sidecar as an Android shared library and drop it into
# the app's jniLibs, so the app can run the transport in-process over JNI (iroh on
# Android needs the app's JNI context; transport spec section 2.6).
#
# Requirements: rustup target `aarch64-linux-android`, `cargo-ndk`, and an Android
# NDK. Point ANDROID_NDK_HOME at the NDK (for example the Homebrew cask installs it
# at /opt/homebrew/share/android-ndk).
#
# Usage: ANDROID_NDK_HOME=/path/to/ndk scripts/build-android-sidecar.sh
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
jni_libs="$repo_root/app/app/src/main/jniLibs"

if [[ -z "${ANDROID_NDK_HOME:-}" ]]; then
    echo "error: set ANDROID_NDK_HOME to your Android NDK path" >&2
    exit 1
fi

echo "Building sotto-sidecar cdylib for arm64-v8a into $jni_libs"
cd "$repo_root/sidecar"
cargo ndk -t arm64-v8a -o "$jni_libs" build --release --lib

echo "Done. Packaged libraries:"
ls -1 "$jni_libs/arm64-v8a"
