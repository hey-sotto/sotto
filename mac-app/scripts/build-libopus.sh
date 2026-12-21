#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

#
# Build libopus (BSD-3-Clause) for the Mac recognizer bundle.
#
# Downloads the pinned upstream release tarball, verifies its sha256 and builds an arm64
# dylib whose install name is @loader_path/libopus.dylib, so it relocates next to the frozen
# recognizer executable (docs: server/stt/CLAUDE.md, "Finding libopus"). Writes two files to
# the output folder: libopus.dylib and LICENSE-libopus.txt (the tarball's COPYING, for the
# licenses screen). The build happens in a temp directory that is removed on exit. Nothing
# is installed anywhere else, and the recognizer never downloads libopus at runtime.
#
# The pin: opus 1.6.1 from downloads.xiph.org. The sha256 matches the official
# SHA256SUMS.txt in that directory. To bump, change both values together.
#
# Usage:
#   ./scripts/build-libopus.sh <output-dir>      (the folder must not hold a libopus.dylib)
set -euo pipefail

OPUS_VERSION="1.6.1"
OPUS_SHA256="6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1"
OPUS_URL="https://downloads.xiph.org/releases/opus/opus-${OPUS_VERSION}.tar.gz"
MIN_MACOS="14.0"

if [[ $# -ne 1 ]]; then
  echo "usage: $0 <output-dir>" >&2
  exit 2
fi
mkdir -p "$1"
output_dir="$(cd "$1" && pwd)"
if [[ -e "$output_dir/libopus.dylib" ]]; then
  echo "refusing to overwrite $output_dir/libopus.dylib" >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "==> Fetching opus $OPUS_VERSION"
curl --fail --silent --show-error --location --output "$work/opus.tar.gz" "$OPUS_URL"
actual="$(shasum -a 256 "$work/opus.tar.gz" | cut -d' ' -f1)"
if [[ "$actual" != "$OPUS_SHA256" ]]; then
  echo "sha256 mismatch for opus $OPUS_VERSION: got $actual" >&2
  exit 1
fi

tar -xzf "$work/opus.tar.gz" -C "$work"
src="$work/opus-$OPUS_VERSION"

echo "==> Building the arm64 dylib"
(
  cd "$src"
  export CFLAGS="-O2 -arch arm64 -mmacosx-version-min=$MIN_MACOS"
  export LDFLAGS="-arch arm64 -mmacosx-version-min=$MIN_MACOS"
  ./configure --quiet --host=aarch64-apple-darwin --prefix="$work/prefix" \
    --enable-shared --disable-static --disable-doc --disable-extra-programs
  make --quiet -j"$(sysctl -n hw.ncpu)"
  make --quiet install >/dev/null
)

built="$work/prefix/lib/libopus.0.dylib"
cp "$built" "$output_dir/libopus.dylib"
chmod u+w "$output_dir/libopus.dylib"
install_name_tool -id "@loader_path/libopus.dylib" "$output_dir/libopus.dylib"
# install_name_tool invalidates the ad-hoc signature; the app signs the bundle later.
codesign --force --sign - "$output_dir/libopus.dylib" >/dev/null 2>&1 || true
cp "$src/COPYING" "$output_dir/LICENSE-libopus.txt"

echo "==> Done: $output_dir/libopus.dylib"
lipo -archs "$output_dir/libopus.dylib"
otool -D "$output_dir/libopus.dylib" | tail -1
