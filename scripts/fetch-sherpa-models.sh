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
MANIFEST="$ROOT/scripts/sherpa-models.sha256"
sha256_of() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }
# fetch URL DEST: download with --fail, then check the file against its line in the manifest
# (keyed by the URL's file name) before anything uses it. A missing line or a wrong hash aborts.
fetch() {
  local url="$1" dest="$2" name want got
  name="${url##*/}"
  want="$(awk -v n="$name" '$2 == n { print $1 }' "$MANIFEST")"
  if [ -z "$want" ]; then echo "error: $name has no sha256 in $MANIFEST." >&2; exit 1; fi
  curl --fail -sSL -o "$dest" "$url"
  got="$(sha256_of "$dest")"
  if [ "$got" != "$want" ]; then
    rm -f "$dest"
    echo "error: $name sha256 is $got, expected $want. Nothing was installed from it." >&2
    exit 1
  fi
}
mkdir -p "$LIBS" "$ASSETS/stt-en" "$ASSETS/punct-en" "$ASSETS/case-en" "$ASSETS/tts-en"

echo "AAR…";   fetch "https://github.com/k2-fsa/sherpa-onnx/releases/download/v${V}/sherpa-onnx-${V}.aar" "$TMP/aar"
mv "$TMP/aar" "$LIBS/sherpa-onnx-${V}.aar"

echo "STT…";   fetch "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-en-2023-06-21.tar.bz2" "$TMP/stt.tar.bz2"
tar xjf "$TMP/stt.tar.bz2" -C "$TMP"
S="$TMP/sherpa-onnx-streaming-zipformer-en-2023-06-21"
cp "$S"/encoder-epoch-99-avg-1.int8.onnx "$S"/decoder-epoch-99-avg-1.int8.onnx \
   "$S"/joiner-epoch-99-avg-1.int8.onnx "$S"/tokens.txt "$ASSETS/stt-en/"

# The recognizer's bpe.vocab, which modified beam search needs to encode the per-utterance
# hotwords (command phrases and contact names, issue #450). The release tarball ships none, so
# it is generated from the bpe.model the model was trained with (Apache-2.0, the model's own
# icefall training repo) using the logic of sherpa-onnx's scripts/export_bpe_vocab.py
# (Apache-2.0, v1.13.3): one "piece<TAB>score" line per id. Both hashes are pinned, so a moved
# upstream file or a different tokenizer fails here instead of silently shipping a vocabulary
# that does not match tokens.txt. Do not reuse case-en/bpe.vocab: that is the truecasing
# model's vocabulary, not this one. Without the file the app falls back to greedy decoding with
# no hotwords, so a missing tokenizer is reported at the end rather than aborting the rest.
# Pinned to a repository commit, not main, so the URL itself cannot drift.
STT_BPE_MODEL_URL="https://huggingface.co/marcoyang/icefall-libri-giga-pruned-transducer-stateless7-streaming-2023-04-04/resolve/df8a1ee67abb67244b87d8011ec64ba46c6e97c0/data/lang_bpe_500/bpe.model"
STT_BPE_MODEL_SHA256="c53433de083c4a6ad12d034550ef22de68cec62c4f58932a7b6b8b2f1e743fa5"
STT_BPE_VOCAB_SHA256="f191a4935f668fa8cd8e607bcd378404f948321cd3134a5ea13d324ba921673d"
STT_VOCAB_MISSING=""
echo "STT bpe.vocab…"; curl --fail -sSL -o "$TMP/stt-bpe.model" "$STT_BPE_MODEL_URL"
if [ "$(sha256_of "$TMP/stt-bpe.model")" != "$STT_BPE_MODEL_SHA256" ]; then
  echo "error: the STT bpe.model does not match its pinned sha256 ($STT_BPE_MODEL_SHA256)." >&2
  exit 1
fi
rm -f "$ASSETS/stt-en/bpe.vocab"
# The interpreter is pinned too, so a newer default Python with no sentencepiece 0.2.2 wheel does
# not fall into a source build. Errors stay on stderr so a failure says why.
if (cd "$TMP" && uv run --quiet --no-project --python 3.12 --with sentencepiece==0.2.2 python -I -c "
import sentencepiece as spm
sp = spm.SentencePieceProcessor()
sp.load('stt-bpe.model')
with open('stt-bpe.vocab', 'w', encoding='utf-8') as out:
    for i in range(sp.get_piece_size()):
        out.write(f'{sp.id_to_piece(i)}\t{sp.get_score(i)}\n')
"); then
  if [ "$(sha256_of "$TMP/stt-bpe.vocab")" != "$STT_BPE_VOCAB_SHA256" ]; then
    echo "error: the generated stt-en/bpe.vocab does not match its pinned sha256 ($STT_BPE_VOCAB_SHA256)." >&2
    exit 1
  fi
  cp "$TMP/stt-bpe.vocab" "$ASSETS/stt-en/bpe.vocab"
else
  echo "  (could not generate stt-en/bpe.vocab; see the error above)" >&2
  STT_VOCAB_MISSING=1
fi

# Punctuation placement: CT-Transformer (zh-en), for good sentence boundaries.
echo "Punct…"; fetch "https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8.tar.bz2" "$TMP/punct.tar.bz2"
tar xjf "$TMP/punct.tar.bz2" -C "$TMP"
P="$TMP/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8"
rm -f "$ASSETS/punct-en"/*
cp "$P"/model.int8.onnx "$ASSETS/punct-en/"

# Truecasing: the online CNN-BiLSTM punct model, used only to recover proper-noun casing.
echo "Case…";  fetch "https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/sherpa-onnx-online-punct-en-2024-08-06.tar.bz2" "$TMP/case.tar.bz2"
tar xjf "$TMP/case.tar.bz2" -C "$TMP"
C="$TMP/sherpa-onnx-online-punct-en-2024-08-06"
rm -f "$ASSETS/case-en"/*
cp "$C"/model.int8.onnx "$C"/bpe.vocab "$ASSETS/case-en/"

# On-device TTS: Kokoro (English) via sherpa OfflineTts. espeak-ng-data is bundled and
# unpacked to the app's filesDir at runtime (espeak needs a real filesystem path).
echo "TTS…";   fetch "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-en-v0_19.tar.bz2" "$TMP/tts.tar.bz2"
tar xjf "$TMP/tts.tar.bz2" -C "$TMP"
K="$TMP/kokoro-en-v0_19"
rm -rf "$ASSETS/tts-en"; mkdir -p "$ASSETS/tts-en"
cp "$K"/model.onnx "$K"/voices.bin "$K"/tokens.txt "$ASSETS/tts-en/"
cp -R "$K"/espeak-ng-data "$ASSETS/tts-en/"
# Keep only the English pronunciation dictionary. espeak never loads the other languages'
# *_dict files for English TTS, and they are ~16 MB of the bundle (ru_dict alone is 8 MB).
find "$ASSETS/tts-en/espeak-ng-data" -maxdepth 1 -name '*_dict' ! -name 'en_dict' -delete

# Wake word: the 3.3M-parameter gigaspeech KWS zipformer behind the "Hey Sotto" hotword
# service. It is an open-vocabulary keyword spotter, so the phrase is a line of BPE tokens in
# keywords.txt rather than a per-phrase trained model, and it is ~100x smaller than the
# dictation recognizer, which is what makes always-listening affordable on battery.
echo "KWS…";   fetch "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2" "$TMP/kws.tar.bz2"
tar xjf "$TMP/kws.tar.bz2" -C "$TMP"
W="$TMP/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
rm -rf "$ASSETS/kws-en"; mkdir -p "$ASSETS/kws-en"
cp "$W"/encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx \
   "$W"/decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx \
   "$W"/joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx \
   "$W"/tokens.txt "$ASSETS/kws-en/"

# The keyword file is the model's BPE tokenization of the phrase, one keyword per line.
# Derive it from the model's own bpe.model when uv is on PATH (the authoritative route), and
# otherwise fall back to the tokenization checked below, which was produced that way. The
# fallback keeps this script runnable with nothing but curl and tar; the check keeps the two
# honest, because a silently wrong tokenization would simply never fire.
KEYWORD_TOKENS="▁HE Y ▁SO T T O"
printf '%s\n' "$KEYWORD_TOKENS" > "$ASSETS/kws-en/keywords.txt"
# Write first, then verify: a half-populated kws-en (models but no keywords) would build fine
# and only fail at runtime, so an unavailable tokenizer must not abort between the two.
if DERIVED="$(cd "$W" && uv run --quiet --no-project --python 3.12 --with sentencepiece==0.2.2 python -I -c "
import sentencepiece as spm
sp = spm.SentencePieceProcessor()
sp.load('bpe.model')
print(' '.join(sp.encode('HEY SOTTO', out_type=str)))
" 2>/dev/null)"; then
  if [ "$DERIVED" != "$KEYWORD_TOKENS" ]; then
    echo "error: 'HEY SOTTO' tokenizes to '$DERIVED', not the pinned '$KEYWORD_TOKENS'." >&2
    echo "       Update KEYWORD_TOKENS in this script (the model's BPE vocabulary changed)." >&2
    exit 1
  fi
else
  echo "  (no uv or sentencepiece: kept the pinned tokenization without re-deriving it)"
fi

echo "Done: AAR in app/app/libs, models in app/app/src/main/assets/{stt-en,punct-en,case-en,tts-en,kws-en}."
if [ -n "$STT_VOCAB_MISSING" ]; then
  echo "error: stt-en/bpe.vocab was not generated (needs uv and network access for sentencepiece)." >&2
  echo "       Dictation still works, but falls back to greedy decoding with no command or contact hotwords." >&2
  exit 1
fi
