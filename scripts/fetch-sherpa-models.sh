#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Fetch the sherpa-onnx AAR + on-device STT and punctuation models for the Android app.
# None are committed (they are large); this reproduces the local staging. See
# docs/plans/sherpa-onnx-voice-replatform.md for how they are wired.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LIBS="$ROOT/app/app/libs"
ASSETS="$ROOT/app/app/src/main/assets"
V="1.13.3"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
mkdir -p "$LIBS" "$ASSETS/stt-en" "$ASSETS/punct-en" "$ASSETS/case-en" "$ASSETS/tts-en"

echo "AAR…";   curl -L -o "$LIBS/sherpa-onnx-${V}.aar" \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/v${V}/sherpa-onnx-${V}.aar"

echo "STT…";   curl -L -o "$TMP/stt.tar.bz2" \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-en-2023-06-21.tar.bz2"
tar xjf "$TMP/stt.tar.bz2" -C "$TMP"
S="$TMP/sherpa-onnx-streaming-zipformer-en-2023-06-21"
cp "$S"/encoder-epoch-99-avg-1.int8.onnx "$S"/decoder-epoch-99-avg-1.int8.onnx \
   "$S"/joiner-epoch-99-avg-1.int8.onnx "$S"/tokens.txt "$ASSETS/stt-en/"

# Punctuation placement: CT-Transformer (zh-en) — good sentence boundaries.
echo "Punct…"; curl -L -o "$TMP/punct.tar.bz2" \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8.tar.bz2"
tar xjf "$TMP/punct.tar.bz2" -C "$TMP"
P="$TMP/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8"
rm -f "$ASSETS/punct-en"/*
cp "$P"/model.int8.onnx "$ASSETS/punct-en/"

# Truecasing: the online CNN-BiLSTM punct model — used only to recover proper-noun casing.
echo "Case…";  curl -L -o "$TMP/case.tar.bz2" \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/sherpa-onnx-online-punct-en-2024-08-06.tar.bz2"
tar xjf "$TMP/case.tar.bz2" -C "$TMP"
C="$TMP/sherpa-onnx-online-punct-en-2024-08-06"
rm -f "$ASSETS/case-en"/*
cp "$C"/model.int8.onnx "$C"/bpe.vocab "$ASSETS/case-en/"

# On-device TTS: Kokoro (English) via sherpa OfflineTts. espeak-ng-data is bundled and
# unpacked to the app's filesDir at runtime (espeak needs a real filesystem path).
echo "TTS…";   curl -L -o "$TMP/tts.tar.bz2" \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-en-v0_19.tar.bz2"
tar xjf "$TMP/tts.tar.bz2" -C "$TMP"
K="$TMP/kokoro-en-v0_19"
rm -rf "$ASSETS/tts-en"; mkdir -p "$ASSETS/tts-en"
cp "$K"/model.onnx "$K"/voices.bin "$K"/tokens.txt "$ASSETS/tts-en/"
cp -R "$K"/espeak-ng-data "$ASSETS/tts-en/"
# Keep only the English pronunciation dictionary. espeak never loads the other languages'
# *_dict files for English TTS, and they are ~16 MB of the bundle (ru_dict alone is 8 MB).
find "$ASSETS/tts-en/espeak-ng-data" -maxdepth 1 -name '*_dict' ! -name 'en_dict' -delete

echo "Done: AAR in app/app/libs, models in app/app/src/main/assets/{stt-en,punct-en,case-en,tts-en}."
