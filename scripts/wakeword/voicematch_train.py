# SPDX-License-Identifier: AGPL-3.0-or-later
"""Feasibility spike: a text-dependent GE2E d-vector for "Hey Sotto" (issue #390).

Trains a small speaker encoder on the synthetic multi-speaker corpus with generalized
end-to-end loss (Wan et al. 2018), then reports held-out-speaker EER. The point is to see
whether a *phrase-specialized* embedding separates speakers far better than the ~17% EER of
the text-independent CAM++ model. If it does, we redo it on the device's melspec front-end and
export to TFLite.

    uv run --with torch --with torchaudio --with numpy --with soundfile \
        scripts/wakeword/voicematch_train.py --corpus .voicematch/corpus --epochs 40
"""

from __future__ import annotations

import argparse
import glob
import os
import random

import numpy as np
import soundfile as sf
import torch
import torch.nn as nn
import torch.nn.functional as F
import torchaudio

SR = 16_000
N_MELS = 40
FIXED = 24_000  # 1.5 s


def load_mel(path: str, melspec: torchaudio.transforms.MelSpectrogram) -> torch.Tensor:
    wav, sr = sf.read(path, dtype="float32")
    if wav.ndim > 1:
        wav = wav.mean(1)
    x = torch.from_numpy(wav)
    if len(x) < FIXED:
        x = F.pad(x, (0, FIXED - len(x)))
    else:
        x = x[:FIXED]
    m = melspec(x)  # [n_mels, T]
    return torch.log(m + 1e-6).T  # [T, n_mels]


class Encoder(nn.Module):
    """Small GRU d-vector: 2-layer GRU over log-mel, last state -> 128-d L2-normalized."""

    def __init__(self, n_mels: int = N_MELS, hidden: int = 192, dim: int = 128):
        super().__init__()
        self.gru = nn.GRU(n_mels, hidden, num_layers=2, batch_first=True)
        self.proj = nn.Linear(hidden, dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        _, h = self.gru(x)
        return F.normalize(self.proj(h[-1]), dim=-1)


class GE2ELoss(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.w = nn.Parameter(torch.tensor(10.0))
        self.b = nn.Parameter(torch.tensor(-5.0))

    def forward(self, emb: torch.Tensor) -> torch.Tensor:
        # emb: [N, M, D] L2-normalized. Similarity of each utt to every speaker centroid, with the
        # own-speaker centroid computed excluding that utt (the standard GE2E formulation).
        n, m, _ = emb.shape
        centroids = emb.mean(1)  # [N, D]
        sums = emb.sum(1)  # [N, D]
        excl = (sums.unsqueeze(1) - emb) / (m - 1)  # [N, M, D] leave-one-out own centroid
        sim = torch.einsum("nmd,kd->nmk", emb, centroids)  # [N, M, N]
        own = (emb * excl).sum(-1)  # [N, M]
        idx = torch.arange(n, device=emb.device)
        sim[idx, :, idx] = own
        sim = self.w * sim + self.b
        target = idx.view(n, 1).expand(n, m).reshape(-1)
        return F.cross_entropy(sim.reshape(n * m, n), target)


def batches(feats: dict[str, list[torch.Tensor]], n_spk: int, m_utt: int, steps: int):
    spks = list(feats)
    for _ in range(steps):
        chosen = random.sample(spks, n_spk)
        batch = []
        for s in chosen:
            utts = feats[s]
            picks = random.sample(utts, m_utt) if len(utts) >= m_utt else random.choices(utts, k=m_utt)
            batch.append(torch.stack(picks))
        yield torch.stack(batch)  # [N, M, T, n_mels]


def eer(genuine: np.ndarray, impostor: np.ndarray) -> tuple[float, float]:
    ts = np.linspace(-1, 1, 2001)
    frr = np.array([np.mean(genuine < t) for t in ts])
    far = np.array([np.mean(impostor >= t) for t in ts])
    i = int(np.argmin(np.abs(frr - far)))
    return float((frr[i] + far[i]) / 2), float(ts[i])


def evaluate(model: Encoder, feats: dict[str, list[torch.Tensor]], device: str) -> tuple[float, float]:
    model.eval()
    with torch.no_grad():
        embs = {s: F.normalize(model(torch.stack(u).to(device)), dim=-1).cpu() for s, u in feats.items()}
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--n-spk", type=int, default=48)
    ap.add_argument("--m-utt", type=int, default=6)
    ap.add_argument("--steps", type=int, default=60)
    ap.add_argument("--out", default=".voicematch/dvector.pt")
    args = ap.parse_args()

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    melspec = torchaudio.transforms.MelSpectrogram(SR, n_fft=400, hop_length=160, n_mels=N_MELS)

    spk_dirs = sorted(glob.glob(args.corpus + "/spk_*"))
    print(f"loading features for {len(spk_dirs)} speakers on {device} ...")
    feats = {}
    for d in spk_dirs:
        wavs = sorted(glob.glob(d + "/*.wav"))
        if len(wavs) >= 4:
            feats[os.path.basename(d)] = [load_mel(w, melspec) for w in wavs]
    spks = list(feats)
    random.Random(0).shuffle(spks)
    n_test = max(30, len(spks) // 6)
    test = {s: feats[s] for s in spks[:n_test]}
    train = {s: feats[s] for s in spks[n_test:]}
    print(f"train speakers={len(train)}  held-out test speakers={len(test)}")

    model = Encoder().to(device)
    crit = GE2ELoss().to(device)
    opt = torch.optim.Adam(list(model.parameters()) + list(crit.parameters()), lr=1e-3)
    params = sum(p.numel() for p in model.parameters())
    print(f"model params: {params/1e6:.2f}M")

    for ep in range(args.epochs):
        model.train()
        losses = []
        for batch in batches(train, args.n_spk, args.m_utt, args.steps):
            n, m, t, f = batch.shape
            emb = model(batch.reshape(n * m, t, f).to(device)).reshape(n, m, -1)
            loss = crit(emb)
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(list(model.parameters()) + list(crit.parameters()), 3.0)
            opt.step()
            losses.append(float(loss))
        if (ep + 1) % 5 == 0 or ep == 0:
            e, thr = evaluate(model, test, device)
            print(f"epoch {ep + 1:3d}  loss={np.mean(losses):.3f}  held-out EER={100 * e:.2f}%  (thr {thr:.3f})")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    torch.save(model.state_dict(), args.out)
    e, thr = evaluate(model, test, device)
    print(f"\nFINAL held-out-speaker EER = {100 * e:.2f}%  at cosine threshold {thr:.3f}")


if __name__ == "__main__":
    main()
