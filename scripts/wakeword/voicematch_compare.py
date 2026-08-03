# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare two voice-match d-vector models on real enrollment audio (issue #390).

Embeds the owner's real "Hey Sotto" clips (clean, and augmented into noisy/reverberant room
conditions) with each candidate model, and reports how well the owner stays separated from a bank
of other speakers. The point is to see whether the augmentation-trained model holds the owner's
separation under real-world noise better than the clean-trained one.
"""

from __future__ import annotations

import argparse
import glob

import numpy as np
import soundfile as sf

import voicematch_augcache as aug
from voicematch_melfront import DvectorEmbedder

RNG = np.random.default_rng(7)


def unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def evaluate(label: str, model: str, melspec: str, genuine: list[str], corpus: str, noise: str) -> None:
    emb = DvectorEmbedder(melspec, model)
    impostor_wavs = sorted(glob.glob(corpus + "/*/utt_00.wav"))
    idx = np.linspace(0, len(impostor_wavs) - 1, num=min(300, len(impostor_wavs)), dtype=int)
    refs = np.stack([unit(emb.embed(sf.read(impostor_wavs[i], dtype="float32")[0])) for i in idx])

    clips = [sf.read(g, dtype="float32")[0] for g in genuine]
    clean = [unit(emb.embed(c)) for c in clips]
    voiceprint = unit(np.mean(clean, axis=0))

    genuine_clean = [float(clean[i] @ unit(np.mean([clean[j] for j in range(len(clean)) if j != i], axis=0))) for i in range(len(clean))]
    rirs = aug.build_rirs(24)
    noises = sorted(glob.glob(noise + "/*.wav"))
    genuine_noisy = []
    for c in clips:
        for _ in range(3):
            variant = aug.device_sim(aug.add_noise(aug.reverb(c, rirs[RNG.integers(len(rirs))]), aug.load_noise(noises, len(c)), RNG.uniform(4, 14)))
            genuine_noisy.append(float(unit(emb.embed(variant)) @ voiceprint))
    impostor = refs @ voiceprint

    g, gn, im = np.array(genuine_clean), np.array(genuine_noisy), np.array(impostor)
    ts = np.linspace(-1, 1, 2001)
    eer_i = int(np.argmin(np.abs(np.array([np.mean(g < t) for t in ts]) - np.array([np.mean(im >= t) for t in ts]))))
    thr = float(ts[eer_i])
    print(f"\n=== {label} ===")
    print(f"  clean genuine : mean={g.mean():.3f} min={g.min():.3f}")
    print(f"  noisy genuine : mean={gn.mean():.3f} min={gn.min():.3f}  (room reverb + noise)")
    print(f"  impostors     : mean={im.mean():.3f} max={im.max():.3f}")
    print(f"  EER~{100 * (np.mean(g < thr) + np.mean(im >= thr)) / 2:.1f}% @ {thr:.3f}   noisy-you rejected @0.45: {100 * np.mean(gn < 0.45):.0f}%")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--melspec", required=True)
    ap.add_argument("--clean-model", required=True)
    ap.add_argument("--aug-model", required=True)
    ap.add_argument("--genuine", required=True)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--noise", required=True)
    args = ap.parse_args()
    genuine = sorted(glob.glob(args.genuine + "/*.wav"))
    evaluate("CLEAN-trained model (current)", args.clean_model, args.melspec, genuine, args.corpus, args.noise)
    evaluate("AUGMENTATION-trained model (new)", args.aug_model, args.melspec, genuine, args.corpus, args.noise)


if __name__ == "__main__":
    main()
