# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare enrollment schemes at a matched security level (issue #390).

The literature (RedDots arXiv:2007.08004; Apple Personalized Hey Siri) says: do NOT average noisy
copies into one voiceprint (it drags the centroid off the speaker and costs clean accepts); keep
the clean vectors plus augmented variants as a SET and score a wake as the max cosine over the set.
This measures, on the owner's real clips, each scheme's owner-reject rate (FRR) on clean and noisy
held-out utterances at a threshold fixed to a 1% impostor-accept rate (FAR), so schemes compare at
equal security:

  A   clean centroid (current)
  B   augmented centroid (average clean+aug -> one vector)   [the failure mode]
  SET max cosine over {clean vectors + augmented variants}   [Apple-style set scoring]
"""

from __future__ import annotations

import argparse
import glob

import numpy as np
import soundfile as sf

import voicematch_augcache as aug
from voicematch_enroll_aug import cheap_aug, noisy
from voicematch_melfront import DvectorEmbedder

RNG = np.random.default_rng(5)
TARGET_FAR = 0.01


def unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def score_centroid(vp: np.ndarray):
    return lambda x: float(unit(x) @ vp)


def score_set(members: list[np.ndarray]):
    m = np.stack([unit(v) for v in members])
    return lambda x: float(np.max(m @ unit(x)))


def frr_at_far(genuine: np.ndarray, impostor: np.ndarray) -> tuple[float, float]:
    thr = float(np.quantile(impostor, 1 - TARGET_FAR))
    return thr, float(np.mean(genuine < thr))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--melspec", required=True)
    ap.add_argument("--genuine", required=True)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--noise", required=True)
    ap.add_argument("--variants", type=int, default=2)
    args = ap.parse_args()

    emb = DvectorEmbedder(args.melspec, args.model)
    rirs = aug.build_rirs(24, 0.4, 0.78, 8)
    noises = sorted(glob.glob(args.noise + "/*.wav"))
    imp_wavs = sorted(glob.glob(args.corpus + "/*/utt_00.wav"))
    idx = np.linspace(0, len(imp_wavs) - 1, num=min(300, len(imp_wavs)), dtype=int)
    refs = [unit(emb.embed(sf.read(imp_wavs[i], dtype="float32")[0])) for i in idx]

    clips = [sf.read(g, dtype="float32")[0] for g in sorted(glob.glob(args.genuine + "/*.wav"))]
    order = np.arange(len(clips))
    acc = {k: {"gc": [], "gn": [], "im": []} for k in ("A_clean", "B_avg", "SET_max")}

    for _ in range(25):
        RNG.shuffle(order)
        enroll = [clips[i] for i in order[:5]]
        test = [clips[i] for i in order[5:]]
        clean_e = [emb.embed(c) for c in enroll]
        aug_e = [emb.embed(cheap_aug(c)) for c in enroll for _ in range(args.variants)]
        scorers = {
            "A_clean": score_centroid(unit(np.mean(clean_e, axis=0))),
            "B_avg": score_centroid(unit(np.mean(clean_e + aug_e, axis=0))),
            "SET_max": score_set(clean_e + aug_e),
        }
        tc = [emb.embed(t) for t in test]
        tn = [emb.embed(noisy(t, rirs, noises)) for t in test for _ in range(3)]
        for name, s in scorers.items():
            acc[name]["gc"] += [s(e) for e in tc]
            acc[name]["gn"] += [s(e) for e in tn]
            acc[name]["im"] += [s(r) for r in refs]

    print(f"model={args.model.split('/')[-1]}  folds=25  enroll-variants={args.variants}  (threshold fixed at 1% FAR)\n")
    print(f"{'scheme':10s} {'FRR clean':>10s} {'FRR noisy':>10s}")
    for name in ("A_clean", "B_avg", "SET_max"):
        g, n_, im = np.array(acc[name]["gc"]), np.array(acc[name]["gn"]), np.array(acc[name]["im"])
        _, frc = frr_at_far(g, im)
        _, frn = frr_at_far(n_, im)
        print(f"{name:10s} {100 * frc:9.0f}% {100 * frn:9.0f}%")


if __name__ == "__main__":
    main()
