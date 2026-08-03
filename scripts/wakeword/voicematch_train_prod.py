# SPDX-License-Identifier: AGPL-3.0-or-later
"""Production text-dependent d-vector for voice match (issue #390).

Trains an export-safe TDNN speaker embedding on the device's own 32-bin melspectrogram
front-end (feature parity with the phone), with generalized end-to-end loss, position
randomization (the wake window places the phrase anywhere in ~1.5 s), and light augmentation
(SpecAugment, gain, mel-space noise) so it does not overfit clean synthetic timbre. Reports
held-out-speaker EER, then exports the encoder to ONNX -> onnx2tf -> TFLite with a parity check.

    uv run --with torch --with ai-edge-litert --with numpy --with soundfile \
        scripts/wakeword/voicematch_train_prod.py --corpus .voicematch/corpus \
        --melspec ../../app/app/src/main/assets/oww/melspectrogram.tflite --epochs 60
"""

from __future__ import annotations

import argparse
import glob
import os
import random
import subprocess

import numpy as np
import soundfile as sf
import torch
import torch.nn as nn
import torch.nn.functional as F

from voicematch_melfront import MEL_BINS, MelFront

FIXED = 147  # frames ~= 1.5 s window the phone snapshots at a detection


def cache_features(corpus: str, melspec: str, cache: str) -> None:
    # Prefix-agnostic: the cache may be pre-filled by voicematch_augcache (augmented variants), in
    # which case this is a no-op; otherwise it computes clean mel from the corpus.
    if os.path.isdir(cache) and glob.glob(cache + "/*/*.npy"):
        return
    mf = MelFront(melspec)
    for d in sorted(glob.glob(corpus + "/*")):
        out = os.path.join(cache, os.path.basename(d))
        os.makedirs(out, exist_ok=True)
        for w in sorted(glob.glob(d + "/*.wav")):
            wav, _ = sf.read(w, dtype="float32")
            np.save(os.path.join(out, os.path.basename(w)[:-4] + ".npy"), mf(wav).astype(np.float32))
    print(f"cached mel features -> {cache}")


SILENCE = 2.0  # melspec of near-silence after x/10+2 sits near this; the pad fill


def place(mel: np.ndarray, train: bool) -> np.ndarray:
    """Put a variable-length [t,32] utterance into a fixed [FIXED,32] window (phrase positioned)."""
    t = mel.shape[0]
    buf = np.full((FIXED, MEL_BINS), SILENCE, dtype=np.float32)
    if t >= FIXED:
        return mel[:FIXED]
    start = random.randint(0, FIXED - t) if train else (FIXED - t)  # eval: phrase at window end
    buf[start : start + t] = mel
    return buf


def augment(x: np.ndarray) -> np.ndarray:
    x = x + np.random.uniform(-0.3, 0.3)  # random gain/offset
    x = x + np.random.randn(*x.shape).astype(np.float32) * 0.1  # mel-space noise
    for _ in range(random.randint(0, 2)):  # SpecAugment time masks
        w = random.randint(3, 16)
        s = random.randint(0, max(0, FIXED - w))
        x[s : s + w, :] = SILENCE
    for _ in range(random.randint(0, 2)):  # freq masks
        w = random.randint(2, 8)
        s = random.randint(0, MEL_BINS - w)
        x[:, s : s + w] = SILENCE
    return x


class TDNN(nn.Module):
    def __init__(self, n_mels: int = MEL_BINS, dim: int = 128):
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv1d(n_mels, 192, 5, padding=2), nn.ReLU(), nn.BatchNorm1d(192),
            nn.Conv1d(192, 192, 3, dilation=2, padding=2), nn.ReLU(), nn.BatchNorm1d(192),
            nn.Conv1d(192, 192, 3, dilation=3, padding=3), nn.ReLU(), nn.BatchNorm1d(192),
            nn.Conv1d(192, 256, 1), nn.ReLU(), nn.BatchNorm1d(256),
        )
        self.proj = nn.Linear(512, dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:  # x: [B, T, n_mels]
        h = self.net(x.transpose(1, 2))
        stats = torch.cat([h.mean(-1), torch.sqrt(h.var(-1, unbiased=False) + 1e-5)], dim=-1)
        return F.normalize(self.proj(stats), dim=-1)


class GE2ELoss(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.w = nn.Parameter(torch.tensor(10.0))
        self.b = nn.Parameter(torch.tensor(-5.0))

    def forward(self, emb: torch.Tensor) -> torch.Tensor:
        n, m, _ = emb.shape
        centroids = emb.mean(1)
        excl = (emb.sum(1, keepdim=True) - emb) / (m - 1)
        sim = torch.einsum("nmd,kd->nmk", emb, centroids)
        idx = torch.arange(n, device=emb.device)
        sim[idx, :, idx] = (emb * excl).sum(-1)
        sim = self.w * sim + self.b
        tgt = idx.view(n, 1).expand(n, m).reshape(-1)
        return F.cross_entropy(sim.reshape(n * m, n), tgt)


def load(cache: str) -> dict[str, list[np.ndarray]]:
    feats = {}
    for d in sorted(glob.glob(cache + "/*")):
        if not os.path.isdir(d):
            continue
        mels = [np.load(p) for p in sorted(glob.glob(d + "/*.npy"))]
        if len(mels) >= 4:
            feats[os.path.basename(d)] = mels
    return feats


def eer(g: np.ndarray, im: np.ndarray) -> tuple[float, float]:
    ts = np.linspace(-1, 1, 4001)
    frr = np.array([np.mean(g < t) for t in ts])
    far = np.array([np.mean(im >= t) for t in ts])
    i = int(np.argmin(np.abs(frr - far)))
    return float((frr[i] + far[i]) / 2), float(ts[i])


def evaluate(model: TDNN, feats: dict[str, list[np.ndarray]], device: str) -> tuple[float, float]:
    model.eval()
    embs = {}
    with torch.no_grad():
        for s, mels in feats.items():
            x = torch.from_numpy(np.stack([place(m, False) for m in mels])).to(device)
            embs[s] = F.normalize(model(x), dim=-1).cpu()
    g, im = [], []
    spks = list(embs)
    for s in spks:
        e = embs[s]
        vp = F.normalize(e[:-1].mean(0), dim=0)
        g.append(float(e[-1] @ vp))
        for o in spks:
            if o != s:
                im += [float(x @ vp) for x in embs[o]]
    return eer(np.array(g), np.array(im))


def batch(feats, spks, n_spk, m_utt):
    chosen = random.sample(spks, n_spk)
    out = []
    for s in chosen:
        mels = feats[s]
        picks = random.sample(mels, m_utt) if len(mels) >= m_utt else random.choices(mels, k=m_utt)
        out.append(np.stack([augment(place(m, True)) for m in picks]))
    return torch.from_numpy(np.stack(out))  # [N, M, T, mels]


def export(model: TDNN, out_dir: str) -> None:
    model.eval().cpu()
    onnx_p = os.path.join(out_dir, "hey_sotto_speaker.onnx")
    torch.onnx.export(
        model, torch.randn(1, FIXED, MEL_BINS), onnx_p,
        input_names=["mel"], output_names=["dvector"], opset_version=13, dynamo=False,
    )
    subprocess.run(["onnx2tf", "-i", onnx_p, "-o", os.path.join(out_dir, "tf"), "-kat", "mel"], check=True, capture_output=True)
    tfl = os.path.join(out_dir, "tf", "hey_sotto_speaker_float32.tflite")
    import onnxruntime as ort
    from ai_edge_litert.interpreter import Interpreter

    x = np.random.randn(1, FIXED, MEL_BINS).astype(np.float32)
    o = ort.InferenceSession(onnx_p).run(None, {"mel": x})[0]
    it = Interpreter(tfl); it.allocate_tensors()
    ind, outd = it.get_input_details()[0], it.get_output_details()[0]
    it.set_tensor(ind["index"], x); it.invoke(); t = it.get_tensor(outd["index"])
    cos = float(np.dot(o.ravel(), t.ravel()) / (np.linalg.norm(o) * np.linalg.norm(t)))
    print(f"exported {tfl}  size={os.path.getsize(tfl) // 1024}KB  onnx<->tflite cosine={cos:.6f}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--melspec", required=True)
    ap.add_argument("--cache", default=".voicematch/melcache")
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--n-spk", type=int, default=48)
    ap.add_argument("--m-utt", type=int, default=6)
    ap.add_argument("--steps", type=int, default=60)
    ap.add_argument("--out", default=".voicematch/prod")
    args = ap.parse_args()

    cache_features(args.corpus, args.melspec, args.cache)
    feats = load(args.cache)
    spks = list(feats); random.Random(0).shuffle(spks)
    n_test = max(40, len(spks) // 6)
    test = {s: feats[s] for s in spks[:n_test]}
    train = {s: feats[s] for s in spks[n_test:]}
    trspk = list(train)
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    print(f"train={len(train)} test={len(test)} device={device}")

    model = TDNN().to(device); crit = GE2ELoss().to(device)
    opt = torch.optim.Adam(list(model.parameters()) + list(crit.parameters()), lr=1e-3)
    print(f"params {sum(p.numel() for p in model.parameters()) / 1e6:.2f}M")
    best = 1.0
    for ep in range(args.epochs):
        model.train(); losses = []
        for _ in range(args.steps):
            b = batch(train, trspk, args.n_spk, args.m_utt).to(device)
            n, m, t, f = b.shape
            emb = model(b.reshape(n * m, t, f)).reshape(n, m, -1)
            loss = crit(emb)
            opt.zero_grad(); loss.backward()
            nn.utils.clip_grad_norm_(list(model.parameters()) + list(crit.parameters()), 3.0)
            opt.step(); losses.append(loss.item())
        if (ep + 1) % 5 == 0 or ep == 0:
            e, thr = evaluate(model, test, device)
            best = min(best, e)
            print(f"epoch {ep + 1:3d} loss={np.mean(losses):.3f} held-out EER={100 * e:.2f}% thr={thr:.3f}")
    os.makedirs(args.out, exist_ok=True)
    torch.save(model.state_dict(), os.path.join(args.out, "model.pt"))
    e, thr = evaluate(model, test, device)
    print(f"\nFINAL held-out EER={100 * e:.2f}% (best {100 * best:.2f}%) thr={thr:.3f}")
    export(model, args.out)


if __name__ == "__main__":
    main()
