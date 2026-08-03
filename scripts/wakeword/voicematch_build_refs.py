# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the voice-match impostor/reference embedding bank (issue #390).

Synthesizes "Hey Sotto" across many distinct Piper speakers (the same multi-speaker
Piper family the wake-word training uses), embeds each with the app's sherpa speaker
model, and writes:

  - an ``.npz`` of per-speaker embeddings (for the offline threshold study), and
  - the app's ``assets/oww/voicematch_refs.bin`` reference bank (SVR1), so the phone can
    show, at enrollment, how distinct the owner's voice is from a set of other voices.

Run (from repo root):

    uv run --with sherpa-onnx --with piper-tts --with numpy --with scipy --with soundfile \
        scripts/wakeword/voicematch_build_refs.py \
        --piper-model /path/to/en_US-libritts_r-medium.onnx \
        --model app/app/src/main/assets/oww/speaker_embedding.onnx \
        --num 200 \
        --npz scripts/wakeword/.voicematch/impostors.npz \
        --asset app/app/src/main/assets/oww/voicematch_refs.bin
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from piper import PiperVoice, SynthesisConfig

import voicematch_common as vm


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--piper-model", required=True, help="Multi-speaker Piper .onnx (its .json sits beside it)")
    ap.add_argument("--model", required=True, help="The app's sherpa speaker_embedding.onnx")
    ap.add_argument("--num", type=int, default=200, help="How many distinct speakers to sample")
    ap.add_argument("--phrase", default="Hey Sotto")
    ap.add_argument("--npz", required=True, help="Output .npz of per-speaker embeddings")
    ap.add_argument("--asset", help="Optional: write the app SVR1 reference bank here too")
    args = ap.parse_args()

    voice = PiperVoice.load(args.piper_model, args.piper_model + ".json")
    total = voice.config.num_speakers
    ids = np.linspace(0, total - 1, num=min(args.num, total), dtype=int).tolist()
    print(f"piper speakers available={total}, sampling {len(ids)}")

    ext = vm.load_extractor(args.model)
    embeddings = []
    for i, spk in enumerate(ids):
        chunks = list(voice.synthesize(args.phrase, SynthesisConfig(speaker_id=int(spk))))
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        sr = chunks[0].sample_rate
        embeddings.append(vm.embed_samples(ext, audio, sr))
        if (i + 1) % 25 == 0:
            print(f"  embedded {i + 1}/{len(ids)}")

    rows = np.stack(embeddings)
    Path(args.npz).parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.npz, embeddings=rows, speaker_ids=np.array(ids))
    print(f"wrote {args.npz}  shape={rows.shape}")

    if args.asset:
        Path(args.asset).parent.mkdir(parents=True, exist_ok=True)
        vm.write_reference_bank(args.asset, rows)
        print(f"wrote {args.asset}  ({rows.shape[0]} refs, dim {rows.shape[1]})")


if __name__ == "__main__":
    main()
