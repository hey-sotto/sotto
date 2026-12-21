# sotto recognizer service

See [`server/stt/CLAUDE.md`](../CLAUDE.md) for the contract and invariants.

Opus is decoded with libopus (BSD-3-Clause) through `ctypes`. Install `libopus0` (Linux) or
point `SOTTO_RECOGNIZER_LIBOPUS` at the library (macOS, `/opt/homebrew/lib/libopus.dylib`
with Homebrew). The Mac app bundle ships its own build from `mac-app/scripts/build-libopus.sh`.
