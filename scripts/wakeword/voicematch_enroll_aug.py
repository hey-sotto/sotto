# SPDX-License-Identifier: AGPL-3.0-or-later
"""Does enrollment-time augmentation help? An empirical test on real clips (issue #390).

Keeps the shipped (clean-trained) model fixed and asks whether augmenting the owner's enrollment
utterances (embedding clean + noisy/reverberant variants and averaging) produces a voiceprint and
threshold that accept the owner better in a noisy room, without hurting clean acceptance or letting
impostors in. Rotates enroll/test folds over the owner's clips and compares:

  A = clean enrollment (current behavior)
  B = augmentation-at-enrollment

Reported per fold, averaged: each scheme's own leave-one-out self-consistency and the resulting
per-user threshold, then the owner-reject rate (FRR) on held-out clean and noisy utterances at that
threshold, and the impostor-accept rate (FAR).
"""

from __future__ import annotations

import argparse
import glob

import numpy as np
import soundfile as sf

import voicematch_augcache as aug
from voicematch_melfront import DvectorEmbedder

RNG = np.random.default_rng(11)


def unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def noisy(x: np.ndarray, rirs, noises) -> np.ndarray:
    return aug.device_sim(aug.add_noise(aug.reverb(x, rirs[RNG.integers(len(rirs))]), aug.load_noise(noises, len(x)), RNG.uniform(8, 22)))


def cheap_aug(x: np.ndarray) -> np.ndarray:
    """The augmentation cheap enough to run on-device in Kotlin: a synthetic decaying-IR reverb
    (impulse + random early reflections + exponential tail, no RIR dataset), white noise at a random
    SNR, and a soft low-pass. Deliberately not the ESC-50/pyroomacoustics augmentation, so this
    proves the shippable path helps against *real* noise."""
    from scipy.signal import fftconvolve, butter, lfilter

    ir = np.zeros(int(0.12 * aug.SR), dtype=np.float32)
    ir[0] = 1.0
    for _ in range(int(RNG.integers(2, 5))):
        ir[RNG.integers(1, len(ir))] += RNG.uniform(-0.25, 0.25)
    ir *= np.exp(-np.arange(len(ir)) / (aug.SR * RNG.uniform(0.02, 0.06))).astype(np.float32)
    y = fftconvolve(x, ir)[: len(x)].astype(np.float32)
    snr = RNG.uniform(15, 28)
    n = RNG.standard_normal(len(y)).astype(np.float32)
    scale = np.sqrt((np.mean(y**2) + 1e-9) / (np.mean(n**2) + 1e-9) / (10 ** (snr / 10)))
    y = y + n * scale
    b, a = butter(2, RNG.uniform(6800, 7800) / (aug.SR / 2), btype="low")
    y = lfilter(b, a, y).astype(np.float32)
    return (y / (np.max(np.abs(y)) + 1e-9) * RNG.uniform(0.4, 0.9)).astype(np.float32)


def threshold_from(voiceprint, enroll_embs, refs) -> tuple[float, float]:
    # Leave-one-out self-consistency, then the per-user threshold at the midpoint to the nearest
    # reference voice (the app's rule), so A and B are calibrated the same way.
    n = len(enroll_embs)
    if n < 2:
        sc = 1.0
    else:
        sc = float(np.mean([float(unit(enroll_embs[i]) @ unit(np.mean([enroll_embs[j] for j in range(n) if j != i], axis=0))) for i in range(n)]))
    nearest = float(np.max(refs @ voiceprint))
    thr = float(np.clip(min((nearest + sc) / 2, sc - 0.05), 0.35, 0.7))
    return sc, thr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--melspec", required=True)
    ap.add_argument("--genuine", required=True)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--noise", required=True)
    ap.add_argument("--variants", type=int, default=3)
    ap.add_argument("--cheap-enroll", action="store_true", help="Use on-device-cheap augmentation for enrollment")
    args = ap.parse_args()
    enroll_aug = cheap_aug if args.cheap_enroll else (lambda x: noisy(x, rirs, noises))

    emb = DvectorEmbedder(args.melspec, args.model)
    rirs = aug.build_rirs(24, 0.4, 0.78, 8)
    noises = sorted(glob.glob(args.noise + "/*.wav"))
    imp_wavs = sorted(glob.glob(args.corpus + "/*/utt_00.wav"))
    idx = np.linspace(0, len(imp_wavs) - 1, num=min(300, len(imp_wavs)), dtype=int)
    refs = np.stack([unit(emb.embed(sf.read(imp_wavs[i], dtype="float32")[0])) for i in idx])

    clips = [sf.read(g, dtype="float32")[0] for g in sorted(glob.glob(args.genuine + "/*.wav"))]
    order = np.arange(len(clips))
    res = {k: {"frr_clean": [], "frr_noisy": [], "far": [], "thr": [], "sc": []} for k in ("A_clean", "B_aug")}

    for _ in range(20):
        RNG.shuffle(order)
        enroll = [clips[i] for i in order[:5]]
        test = [clips[i] for i in order[5:]]
        clean_e = [emb.embed(c) for c in enroll]
        aug_e = []
        for c in enroll:
            aug_e.append(emb.embed(c))
            for _ in range(args.variants):
                aug_e.append(emb.embed(enroll_aug(c)))
        schemes = {
            "A_clean": (unit(np.mean(clean_e, axis=0)), clean_e),
            "B_aug": (unit(np.mean(aug_e, axis=0)), aug_e),
        }
        test_clean = [emb.embed(t) for t in test]
        test_noisy = [emb.embed(noisy(t, rirs, noises)) for t in test for _ in range(args.variants)]
        for name, (vp, ens) in schemes.items():
            sc, thr = threshold_from(vp, ens, refs)
            res[name]["sc"].append(sc)
            res[name]["thr"].append(thr)
            res[name]["frr_clean"].append(float(np.mean([unit(e) @ vp < thr for e in test_clean])))
            res[name]["frr_noisy"].append(float(np.mean([unit(e) @ vp < thr for e in test_noisy])))
            res[name]["far"].append(float(np.mean((refs @ vp) >= thr)))

    print(f"model={args.model.split('/')[-1]}  folds=20  enroll-variants={args.variants}\n")
    print(f"{'scheme':10s} {'self-cons':>9s} {'threshold':>9s} {'FRR clean':>10s} {'FRR noisy':>10s} {'FAR':>7s}")
    for name in ("A_clean", "B_aug"):
        r = res[name]
        print(f"{name:10s} {np.mean(r['sc']):9.3f} {np.mean(r['thr']):9.3f} {100 * np.mean(r['frr_clean']):9.0f}% {100 * np.mean(r['frr_noisy']):9.0f}% {100 * np.mean(r['far']):6.1f}%")


if __name__ == "__main__":
    main()
