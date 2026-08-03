# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate a synthetic multi-speaker "Hey Sotto" corpus for TD-SV training (issue #390).

Uses a multi-speaker Piper model to render the fixed wake phrase for many speakers, several
stochastic utterances each (varied length/noise for intra-speaker variation), 16 kHz mono wav,
laid out as ``<out>/<speaker_id>/<utt>.wav`` so the GE2E trainer can sample N speakers x M utts.

    uv run --with piper-tts --with numpy --with soundfile scripts/wakeword/voicematch_gen_corpus.py \
        --piper-model /path/to/en_US-libritts_r-medium.onnx --speakers 350 --utts 8 --out .voicematch/corpus
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import soundfile as sf
from piper import PiperVoice, SynthesisConfig

SR = 16_000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--piper-model", required=True)
    ap.add_argument("--phrase", default="Hey Sotto")
    ap.add_argument("--speakers", type=int, default=350)
    ap.add_argument("--utts", type=int, default=8)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", default="spk", help="Speaker dir prefix, so several models can share one corpus")
    args = ap.parse_args()

    voice = PiperVoice.load(args.piper_model, args.piper_model + ".json")
    total = voice.config.num_speakers
    ids = np.linspace(0, total - 1, num=min(args.speakers, total), dtype=int).tolist()
    out = Path(args.out)
    # Deterministic per-utterance synthesis knobs (no Math.random equivalent needed): a small grid
    # of length/noise scales gives each speaker several distinct-but-same-voice renderings.
    lengths = [0.9, 1.0, 1.1, 1.05, 0.95, 1.0, 1.15, 0.85]
    noises = [0.6, 0.8, 1.0, 0.7, 0.9, 0.85, 0.667, 0.75]
    print(f"speakers available={total}, rendering {len(ids)} x {args.utts} utts")
    for n, spk in enumerate(ids):
        d = out / f"{args.prefix}_{int(spk):04d}"
        d.mkdir(parents=True, exist_ok=True)
        for u in range(args.utts):
            cfg = SynthesisConfig(
                speaker_id=int(spk),
                length_scale=lengths[u % len(lengths)],
                noise_scale=noises[u % len(noises)],
                noise_w_scale=0.6 + 0.1 * (u % 4),
            )
            chunks = list(voice.synthesize(args.phrase, cfg))
            audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
            sr = chunks[0].sample_rate
            if sr != SR:
                from scipy.signal import resample_poly

                audio = resample_poly(audio, SR, sr).astype(np.float32)
            sf.write(d / f"utt_{u:02d}.wav", audio, SR)
        if (n + 1) % 50 == 0:
            print(f"  {n + 1}/{len(ids)} speakers")
    print(f"done -> {out}")


if __name__ == "__main__":
    main()
