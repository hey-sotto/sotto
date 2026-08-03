# SPDX-License-Identifier: AGPL-3.0-or-later
"""Real-world augmentation cache for the voice-match d-vector (issue #390).

Turns the clean synthetic "Hey Sotto" corpus into a mel-feature cache with real channel
variation baked in, so a TTS-trained speaker model generalizes to a phone mic in a real room:
each utterance becomes several variants (clean, reverberated, noise-mixed, device-simulated) and
each is run through the device's own melspectrogram front-end and cached for the trainer.

Reverb is convolution with pyroomacoustics random-room impulse responses; noise is ESC-50
ambient plus synthetic babble (overlaid TTS voices, i.e. a TV or a room of people); the device
sim is a band-limit, compressor, and mild quantization approximating a phone capture path.

    uv run --with ai-edge-litert --with numpy --with scipy --with soundfile --with pyroomacoustics \
        scripts/wakeword/voicematch_augcache.py --corpus .voicematch/corpus2 \
        --melspec ../../app/app/src/main/assets/oww/melspectrogram.tflite \
        --noise <ESC-50 audio dir> --cache .voicematch/melcache_aug
"""

from __future__ import annotations

import argparse
import glob
import os

import numpy as np
import pyroomacoustics as pra
import soundfile as sf
from scipy.signal import fftconvolve, resample_poly, butter, lfilter

from voicematch_melfront import MelFront

SR = 16_000
RNG = np.random.default_rng(1234)


def build_rirs(n: int, abs_lo: float = 0.2, abs_hi: float = 0.6, order_hi: int = 14) -> list[np.ndarray]:
    rirs = []
    for _ in range(n):
        dims = [RNG.uniform(3, 8), RNG.uniform(3, 9), RNG.uniform(2.4, 3.5)]
        absorption = float(RNG.uniform(abs_lo, abs_hi))
        room = pra.ShoeBox(dims, fs=SR, materials=pra.Material(absorption), max_order=RNG.integers(4, order_hi))
        src = [RNG.uniform(0.5, dims[0] - 0.5), RNG.uniform(0.5, dims[1] - 0.5), RNG.uniform(1.0, 1.8)]
        mic = [RNG.uniform(0.5, dims[0] - 0.5), RNG.uniform(0.5, dims[1] - 0.5), RNG.uniform(1.0, 1.8)]
        room.add_source(src)
        room.add_microphone(mic)
        room.compute_rir()
        rir = np.asarray(room.rir[0][0], dtype=np.float32)
        rirs.append(rir / (np.max(np.abs(rir)) + 1e-9))
    return rirs


def norm_peak(x: np.ndarray, target: float) -> np.ndarray:
    peak = np.max(np.abs(x)) + 1e-9
    return (x / peak * target).astype(np.float32)


def reverb(x: np.ndarray, rir: np.ndarray) -> np.ndarray:
    y = fftconvolve(x, rir)[: len(x)]
    return norm_peak(y, np.max(np.abs(x)))


def load_noise(paths: list[str], length: int) -> np.ndarray:
    p = paths[RNG.integers(len(paths))]
    w, sr = sf.read(p, dtype="float32")
    if w.ndim > 1:
        w = w.mean(1)
    if sr != SR:
        w = resample_poly(w, SR, sr).astype(np.float32)
    if len(w) < length:
        w = np.tile(w, int(np.ceil(length / len(w))))
    start = RNG.integers(0, max(1, len(w) - length))
    return w[start : start + length]


def babble(corpus_wavs: list[str], length: int) -> np.ndarray:
    mix = np.zeros(length, dtype=np.float32)
    for _ in range(int(RNG.integers(2, 5))):
        w, _ = sf.read(corpus_wavs[RNG.integers(len(corpus_wavs))], dtype="float32")
        if len(w) < length:
            w = np.tile(w, int(np.ceil(length / len(w))))
        mix += w[:length]
    return mix


def add_noise(x: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    sp = np.mean(x**2) + 1e-9
    npow = np.mean(noise**2) + 1e-9
    scale = np.sqrt(sp / npow / (10 ** (snr_db / 10)))
    return (x + noise * scale).astype(np.float32)


def device_sim(x: np.ndarray) -> np.ndarray:
    b, a = butter(4, 7000 / (SR / 2), btype="low")
    y = lfilter(b, a, x).astype(np.float32)
    y = np.tanh(y * RNG.uniform(1.2, 2.2))  # soft compression / limiting
    y = np.round(y * 2048) / 2048  # mild quantization
    return y.astype(np.float32)


def variants(
    x: np.ndarray,
    rirs: list[np.ndarray],
    noises: list[str],
    babble_src: list[str],
    snr_lo: float,
    snr_hi: float,
) -> dict[str, np.ndarray]:
    length = len(x)
    n1 = load_noise(noises, length) if RNG.random() < 0.5 else babble(babble_src, length)
    n2 = load_noise(noises, length)
    return {
        "clean": norm_peak(x, RNG.uniform(0.4, 0.9)),
        "reverb": norm_peak(reverb(x, rirs[RNG.integers(len(rirs))]), RNG.uniform(0.4, 0.9)),
        "noisy": norm_peak(add_noise(x, n1, RNG.uniform(snr_lo, snr_hi)), RNG.uniform(0.4, 0.9)),
        "room": norm_peak(
            device_sim(add_noise(reverb(x, rirs[RNG.integers(len(rirs))]), n2, RNG.uniform(snr_lo, snr_hi))),
            RNG.uniform(0.4, 0.9),
        ),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--melspec", required=True)
    ap.add_argument("--noise", required=True, help="Directory of ambient noise wavs (e.g. ESC-50 audio)")
    ap.add_argument("--cache", required=True)
    ap.add_argument("--rirs", type=int, default=64)
    ap.add_argument("--snr-lo", type=float, default=5.0, help="Lowest SNR (dB) for noise mixing")
    ap.add_argument("--snr-hi", type=float, default=18.0, help="Highest SNR (dB) for noise mixing")
    ap.add_argument("--abs-lo", type=float, default=0.2, help="Lowest wall absorption (more reverb)")
    ap.add_argument("--abs-hi", type=float, default=0.6, help="Highest wall absorption (less reverb)")
    ap.add_argument("--order-hi", type=int, default=14, help="Max reflection order ceiling")
    args = ap.parse_args()

    mel = MelFront(args.melspec)
    rirs = build_rirs(args.rirs, args.abs_lo, args.abs_hi, args.order_hi)
    print(f"built {len(rirs)} room impulse responses")
    noises = sorted(glob.glob(args.noise + "/*.wav"))
    babble_src = sorted(glob.glob(args.corpus + "/*/*.wav"))
    print(f"noise clips={len(noises)}  corpus utts={len(babble_src)}")

    spk_dirs = sorted(glob.glob(args.corpus + "/*"))
    for n, d in enumerate(spk_dirs):
        out = os.path.join(args.cache, os.path.basename(d))
        os.makedirs(out, exist_ok=True)
        for w in sorted(glob.glob(d + "/*.wav")):
            x, _ = sf.read(w, dtype="float32")
            base = os.path.basename(w)[:-4]
            for name, aug in variants(x, rirs, noises, babble_src, args.snr_lo, args.snr_hi).items():
                np.save(os.path.join(out, f"{base}_{name}.npy"), mel(aug).astype(np.float32))
        if (n + 1) % 50 == 0:
            print(f"  {n + 1}/{len(spk_dirs)} speakers")
    print(f"done -> {args.cache}")


if __name__ == "__main__":
    main()
