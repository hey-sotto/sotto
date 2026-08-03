<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# "Hey Sotto" wake-word model

The on-device wake word is a phrase-trained [openWakeWord](https://github.com/dscripka/openWakeWord)
graph, replacing sherpa-onnx's open-vocabulary keyword spotter (whose English model its own
maintainers rate under 10% recognition, and which under-triggered on "Hey Sotto"). Three models
run in sequence on TFLite:

1. `melspectrogram.tflite` — audio to mel frames (openWakeWord, Apache-2.0)
2. `embedding_model.tflite` — Google `speech_embedding` (Apache-2.0)
3. `hey_sotto.tflite` — the trained classifier head (produced here, ours)

TFLite rather than onnxruntime so it coexists with sherpa's bundled `libonnxruntime.so` without
a duplicate native library. The runtime is `TfliteOwwRuntime`; the streaming math is
`OpenWakeWordEngine`.

The models are **not committed** (they are gitignored under `app/app/src/main/assets/oww/`, like
the sherpa models). Reproduce them with the steps below.

## Voice match (optional speaker-embedding model)

Per-user wake-word enrollment (issue #390) doubles as an optional "only wake for my voice" gate.
It needs a fourth model alongside the openWakeWord front-end: a sherpa-onnx speaker-embedding
model, loaded by `SpeakerEmbedder` (`voice/enroll/`) through the shipped sherpa AAR's
`SpeakerEmbeddingExtractor`. Sotto uses 3D-Speaker's CAM++ trained on English VoxCeleb. It is
also **not committed** (gitignored under `assets/oww/`, like the rest); fetch it into place:

```bash
curl -L -o app/app/src/main/assets/oww/speaker_embedding.onnx \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx
```

(The upstream release tag is spelled `speaker-recongition-models`; that is not a typo here.) The
model is ~29 MB and must be named exactly `speaker_embedding.onnx` (see `SpeakerEmbedder.MODEL_ASSET`).
Voice match is optional: if the file is absent the wake word runs unchanged and enrollment simply
hides the voice-match toggle. To confirm it loads, build a debug APK and run enrollment; a device
that produced no speaker model logs `voice match disabled` and offers threshold calibration only.
Any sherpa-compatible speaker-embedding model works; swap the URL and keep the asset name. It is a
casual personalization gate, never authentication (a short phrase is easy to replay).

## Why these training choices

- **Pronunciation.** espeak (Piper's G2P) renders "sotto" as /sˈɑːɾoʊ/ ("SAH-toh"), the wrong
  vowel. `hey_sotto.yaml` uses the spellings `hey soto` / `hey soh toh` / `hey so toe`, which
  render /soʊ/ ("SOH-toh", the *sotto voce* pronunciation). Confirm by ear on a generated clip.
- **False accepts.** "Sotto" is phonetically close to common words, so the config lists
  `auto`, `photo`, `motto`, ... as adversarial negatives for the focal-loss head to separate.
- Positives are synthetic (Piper multi-speaker VITS + SLERP); negatives are real (ACAV100M +
  MUSAN); augmentation is EQ, distortion, real RIR reverb, and SNR-mixed noise. See the
  livekit-wakeword docs for the pipeline internals.

## Reproduce (macOS / Apple Silicon, no CUDA needed)

```bash
brew install espeak-ng ffmpeg portaudio
python3.13 -m venv .venv && source .venv/bin/activate
pip install "livekit-wakeword[train,eval,export]" onnx2tf tensorflow ai-edge-litert openwakeword scipy

# livekit-wakeword shells out to nltk, whose import guard trips when the venv lives under the
# working dir. Run stages from a neutral CWD with the guard disabled:
export NLTK_DISABLE_IMPORT_SECURITY=1
cd /tmp   # any dir that is NOT an ancestor of the venv

CFG=/path/to/scripts/wakeword/hey_sotto.yaml
livekit-wakeword setup --config "$CFG"   # ~16 GB one-time download (Piper, ACAV100M, RIRs, MUSAN)
livekit-wakeword generate "$CFG"
livekit-wakeword augment  "$CFG"
livekit-wakeword train    "$CFG"
livekit-wakeword export   "$CFG"         # -> ./output/hey_sotto/hey_sotto.onnx
livekit-wakeword eval     "$CFG"         # FPPH + recall

# Convert the classifier to TFLite, verify ONNX<->TFLite parity, and stage all three models:
python /path/to/scripts/wakeword/convert_to_tflite.py \
    ./output/hey_sotto/hey_sotto.onnx \
    /path/to/app/app/src/main/assets/oww
```

The last step asserts the TFLite stack matches the ONNX training stack (melspec/embedding/
classifier) and that real positive clips fire, then copies `melspectrogram.tflite`,
`embedding_model.tflite`, and `hey_sotto.tflite` into the app assets.

## Reference eval (this config)

Held-out over ~17.8 h of real negatives: **FPPH 0.0, recall 97.4% @ threshold 0.5**
(99.3% @ 0.1), AUT 0.0002. These are synthetic-positive numbers; real-room recall is lower and
the on-device threshold (`OwwDetector`, default 0.5) is tuned on device (`test:hardware`).
