# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pick the voice-match threshold from real data (issue #390).

Given a directory of the owner's "Hey Sotto" recordings and the impostor embedding bank
(built by ``voicematch_build_refs.py``), this embeds the genuine clips with the app's
sherpa speaker model, builds the enrolled voiceprint the same way ``Voiceprint.kt`` does,
and sweeps the acceptance threshold to report FRR/FAR, the EER, and a recommended
``DEFAULT_SPEAKER_THRESHOLD``.

Because ignoring the real owner is the worst outcome (a false accept only opens voice
mode, and every sensitive action still asks for confirmation), the recommendation targets
a low false-reject rate rather than a balanced EER.

Run (from repo root):

    uv run --with sherpa-onnx --with numpy --with scipy --with soundfile \
        scripts/wakeword/voicematch_eval.py \
        --model app/app/src/main/assets/oww/speaker_embedding.onnx \
        --genuine /path/to/hey_sotto_recordings \
        --impostors scripts/wakeword/.voicematch/impostors.npz \
        --enroll 5 --target-frr 0.05
"""

from __future__ import annotations

import argparse
import glob

import numpy as np

import voicematch_common as vm


def sweep(genuine: np.ndarray, impostor: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    ts = np.linspace(0.5, 1.0, 501)
    frr = np.array([float(np.mean(genuine < t)) for t in ts])
    far = np.array([float(np.mean(impostor >= t)) for t in ts])
    return ts, frr, far


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--genuine", required=True, help="Directory of the owner's Hey Sotto .wav clips")
    ap.add_argument("--impostors", required=True, help=".npz from voicematch_build_refs.py")
    ap.add_argument("--enroll", type=int, default=5, help="How many clips form the voiceprint")
    ap.add_argument("--target-frr", type=float, default=0.05, help="Max owner-reject rate to allow")
    args = ap.parse_args()

    ext = vm.load_extractor(args.model)
    clips = sorted(glob.glob(args.genuine + "/*.wav"))
    if len(clips) <= args.enroll:
        raise SystemExit(f"need more than --enroll={args.enroll} clips, found {len(clips)}")
    embs = [vm.embed_wav(ext, c) for c in clips]

    imp = np.load(args.impostors)["embeddings"]
    imp_u = imp / np.linalg.norm(imp, axis=1, keepdims=True)

    # Leave-one-out over the enroll split so the genuine scores are not measured against clips
    # that built the voiceprint; average the sweep across rotations for a stable estimate.
    genuine, impostor = [], []
    rng = np.random.default_rng(0)
    order = np.arange(len(embs))
    for _ in range(min(10, len(embs))):
        rng.shuffle(order)
        enroll = [embs[i] for i in order[: args.enroll]]
        test = [embs[i] for i in order[args.enroll :]]
        vp = vm.voiceprint(enroll)
        genuine += [vm.cosine(vp, t) for t in test]
        impostor += list(imp_u @ vm.unit(vp))
    genuine = np.array(genuine)
    impostor = np.array(impostor)

    def stat(x: np.ndarray, label: str) -> None:
        print(
            f"{label:20s} n={len(x):5d} mean={x.mean():.3f} p05={np.percentile(x, 5):.3f} "
            f"p50={np.percentile(x, 50):.3f} p95={np.percentile(x, 95):.3f} min={x.min():.3f} max={x.max():.3f}"
        )

    print(f"genuine clips: {len(clips)}  impostor speakers: {len(imp)}")
    stat(genuine, "GENUINE (you)")
    stat(impostor, "IMPOSTOR (bank)")

    ts, frr, far = sweep(genuine, impostor)
    eer_i = int(np.argmin(np.abs(frr - far)))
    print(f"\nEER ~ {100 * (frr[eer_i] + far[eer_i]) / 2:.1f}% at threshold {ts[eer_i]:.3f}")
    # The recommendation: the highest threshold that still keeps owner-reject under the target
    # (fewest impostors through, without frustrating the owner).
    ok = np.where(frr <= args.target_frr)[0]
    rec = float(ts[ok.max()]) if len(ok) else float(ts[eer_i])
    print(f"recommended DEFAULT_SPEAKER_THRESHOLD = {rec:.2f}  (FRR<= {args.target_frr:.0%})")
    print(f"  at {rec:.2f}: FRR={100 * np.mean(genuine < rec):.1f}%  FAR={100 * np.mean(impostor >= rec):.1f}%")
    for t in (0.80, 0.85, 0.88, 0.90, 0.92):
        print(f"  t={t:.2f}: FRR={100 * np.mean(genuine < t):5.1f}%  FAR={100 * np.mean(impostor >= t):5.1f}%")


if __name__ == "__main__":
    main()
