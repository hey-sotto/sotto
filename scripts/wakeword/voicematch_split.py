# SPDX-License-Identifier: AGPL-3.0-or-later
"""Split one recording of repeated "Hey Sotto" into per-utterance clips (issue #390).

Record a single take saying "Hey Sotto" ~15 times with a short pause between each (vary
it: normal, quiet, loud, close, far, fast, slow), in any format ffmpeg can read. This
converts it to 16 kHz mono and cuts it on silence into individual clips for
``voicematch_eval.py``.

    uv run --with numpy --with soundfile scripts/wakeword/voicematch_split.py \
        /path/to/take.m4a scripts/wakeword/.voicematch/genuine
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 16_000
FRAME = 320  # 20 ms
MIN_UTT_MS = 350
MIN_GAP_MS = 250
PAD_MS = 150


def to_wav(src: str) -> str:
    tmp = tempfile.mkstemp(suffix=".wav")[1]
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ac", "1", "-ar", str(SR), "-sample_fmt", "s16", tmp],
        check=True,
    )
    return tmp


def split(samples: np.ndarray) -> list[tuple[int, int]]:
    n_frames = len(samples) // FRAME
    energy = np.array([np.sqrt(np.mean(samples[i * FRAME : (i + 1) * FRAME] ** 2)) for i in range(n_frames)])
    thresh = max(0.01, float(np.percentile(energy, 60)) * 1.5)
    voiced = energy > thresh
    segments, start, gap = [], None, 0
    gap_frames = MIN_GAP_MS // 20
    for i, v in enumerate(voiced):
        if v:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= gap_frames:
                segments.append((start, i - gap))
                start = None
    if start is not None:
        segments.append((start, n_frames))
    pad = (PAD_MS // 20)
    out = []
    for s, e in segments:
        if (e - s) * 20 < MIN_UTT_MS:
            continue
        out.append((max(0, (s - pad)) * FRAME, min(len(samples), (e + pad) * FRAME)))
    return out


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: voicematch_split.py <recording> <out_dir>")
    src, out_dir = sys.argv[1], Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    wav = to_wav(src)
    samples, _ = sf.read(wav, dtype="float32")
    spans = split(samples)
    for i, (a, b) in enumerate(spans, 1):
        sf.write(out_dir / f"clip_{i:02d}.wav", samples[a:b], SR)
    print(f"wrote {len(spans)} clips to {out_dir}")
    if len(spans) < 8:
        print("NOTE: fewer than 8 clips found. Record more repetitions, or increase the pauses.")


if __name__ == "__main__":
    main()
