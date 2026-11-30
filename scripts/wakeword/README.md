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

To use the published models instead of training, run `app/scripts/fetch-wake-models.sh`. It downloads
the assets of the GitHub pre-release named in `app/wakeword-models.sha256` into `assets/oww/`, verifies
every SHA-256, and installs all five files only if all verify (needs an authenticated `gh`).

## Voice match (optional "only wake for my voice")

Per-user wake-word enrollment (issue #390) doubles as an optional "only wake for my voice" gate.
It uses a fourth model alongside the openWakeWord front-end: the trained text-dependent "Hey Sotto"
d-vector `hey_sotto_speaker.tflite` (loaded by `SpeakerEmbedder` in `voice/enroll/`, run over the
same `melspectrogram.tflite` the wake detector already streams), plus `voicematch_refs.bin`, a bank
of reference-speaker embeddings for the enrollment "voice match strength" readout. Both are **not
committed** (gitignored under `assets/oww/`, like the other models) and produced by the pipeline
below. Voice match is optional: if the model is absent the wake word runs unchanged and enrollment
hides the voice-match step. It is a casual personalization gate, never authentication (a short
phrase is easy to replay).

### Why a trained model, not an off-the-shelf speaker model

CAM++ is a **text-independent** speaker model, and on a ~0.8 s identical phrase it is dominated by
phonetic content, not voice identity: measured **EER ~17%** (essentially useless as a gate). This
is the same reason a generic model underperforms on short audio everywhere (an ECAPA-TDNN goes from
2.3% EER at 2 s to 17% at 0.5 s). "Hey Siri" and "Hey Google" avoid this by using **text-dependent**
speaker verification trained on the fixed wake phrase (Apple: 5-utterance enrollment, small d-vector,
4.3% EER; Google: a GE2E LSTM d-vector, 2.4%). So Sotto trains its own small **text-dependent GE2E
d-vector on "Hey Sotto"** and drops CAM++.

A feasibility spike (a 0.38M-param GRU d-vector trained on the synthetic multi-speaker corpus below)
reached **1.5% held-out-speaker EER**, and a TDNN variant exports to TFLite at ~1.2 MB with exact
onnx2tf parity, replacing the 30 MB CAM++ model.

The pipeline (all in this directory, working data under the gitignored `.voicematch/`):

```bash
# 1. Synthesize a multi-speaker "Hey Sotto" corpus (hundreds of Piper speakers x several utts).
uv run --with piper-tts --with numpy --with scipy --with soundfile voicematch_gen_corpus.py \
    --piper-model /path/to/en_US-libritts_r-medium.onnx --speakers 400 --utts 8 --out .voicematch/corpus

# 2a. (spike) Quick GE2E d-vector on a generic mel front-end, to read held-out EER.
uv run --with torch --with torchaudio --with numpy --with soundfile voicematch_train.py \
    --corpus .voicematch/corpus --epochs 40

# 2b. (production) Train on the device's own melspectrogram front-end (feature parity), then
#     export to TFLite with a parity check. Stage the model + a reference bank into assets/oww:
uv run --with torch --with ai-edge-litert --with numpy --with soundfile --with onnx \
    --with onnxscript --with onnx2tf --with tf_keras --with onnx-graphsurgeon --with sng4onnx \
    --with simple_onnx_processing_tools --with onnxsim --with psutil --with tensorflow \
    --with onnxruntime voicematch_train_prod.py --corpus .voicematch/corpus \
    --melspec ../../app/app/src/main/assets/oww/melspectrogram.tflite --epochs 60
cp .voicematch/prod/tf/hey_sotto_speaker_float32.tflite \
    ../../app/app/src/main/assets/oww/hey_sotto_speaker.tflite
# The reference bank (SVR1) powers the enrollment "voice match strength" readout; build it with
# the same model over many distinct speakers (see voicematch_melfront.DvectorEmbedder).

# 3. (offline study) Build the impostor/reference embedding bank + the app SVR1 reference asset.
uv run --with sherpa-onnx --with piper-tts --with numpy --with scipy --with soundfile \
    voicematch_build_refs.py --piper-model .../libritts_r.onnx \
    --model ../../app/app/src/main/assets/oww/speaker_embedding.onnx --num 200 \
    --npz .voicematch/impostors.npz --asset .voicematch/voicematch_refs.bin

# 4. Tune the acceptance threshold against your own recordings (split one take into clips first).
uv run --with numpy --with soundfile voicematch_split.py ~/heysotto.m4a .voicematch/genuine
uv run --with sherpa-onnx --with numpy --with scipy --with soundfile voicematch_eval.py \
    --model .../speaker_embedding.onnx --genuine .voicematch/genuine --impostors .voicematch/impostors.npz
```

The literature is consistent that synthetic positives alone over-confidently cluster: fold in real
speakers and set the final threshold on **real** held-out voices (the same discipline as the 0.30
wake threshold, which was tuned on-device).

### Real-world augmentation experiment (and why the shipped model has none)

`voicematch_gen_corpus.py --prefix` (combining `en_US-libritts_r` + `en_GB-vctk` for accent
diversity), `voicematch_augcache.py` (reverb via pyroomacoustics RIRs, ESC-50 + synthetic-babble
noise, a device-sim band-limit/compress/quantize) and `voicematch_compare.py` (clean vs augmented,
on the owner's real clips both clean and noise-augmented) were used to test whether real-world
augmentation and more speakers improve the model. The finding, on the **one real voice** available:
every retrained variant (more speakers, mild aug, heavy aug) scored better on *synthetic* held-out
speakers but **worse on the real owner** &mdash; augmentation smooths away speaker detail, compressing
the owner's genuine scores toward the impostor crowd and turning a positive worst-case margin into
overlap. For a soft gate, rejecting the owner is the costly failure, so that is the wrong trade. The
sharp clean-trained model is kept; the better robustness path is **enrollment-time** augmentation
(keep the sharp model, make the owner's voiceprint and threshold robust to their own conditions),
tracked separately. The tooling stays for when a corpus of real "Hey Sotto" speakers exists.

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
