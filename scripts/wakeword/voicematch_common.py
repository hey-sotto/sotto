# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared helpers for the voice-match threshold study (issue #390).

Embeds audio with the *same* sherpa-onnx speaker model the Android app bundles
(``SpeakerEmbeddingExtractor`` over ``assets/oww/speaker_embedding.onnx``), so the
cosine scores and any threshold derived here transfer to the device unchanged. The
voiceprint math mirrors ``Voiceprint.kt`` exactly: L2-normalize each embedding, average,
then L2-normalize the mean.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import sherpa_onnx
import soundfile as sf
from scipy.signal import resample_poly

TARGET_SR = 16_000

# The binary reference-bank format the app reads: "SVR1", int32 count, int32 dim, then
# count*dim little-endian float32 (each row an L2-normalized speaker embedding).
_MAGIC = b"SVR1"


def load_extractor(model: str) -> sherpa_onnx.SpeakerEmbeddingExtractor:
    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model, num_threads=1, debug=False, provider="cpu")
    return sherpa_onnx.SpeakerEmbeddingExtractor(cfg)


def embed_samples(ext: sherpa_onnx.SpeakerEmbeddingExtractor, samples: np.ndarray, sr: int) -> np.ndarray:
    """Embed float32 mono samples, resampling to 16 kHz first (the model's rate)."""
    if sr != TARGET_SR:
        samples = resample_poly(samples, TARGET_SR, sr).astype(np.float32)
    stream = ext.create_stream()
    stream.accept_waveform(TARGET_SR, samples)
    stream.input_finished()
    assert ext.is_ready(stream), "extractor was not ready after one utterance"
    return np.asarray(ext.compute(stream), dtype=np.float32)


def embed_wav(ext: sherpa_onnx.SpeakerEmbeddingExtractor, path: str | Path) -> np.ndarray:
    samples, sr = sf.read(str(path), dtype="float32")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    return embed_samples(ext, samples, sr)


def unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v)
    return v if n == 0 else v / n


def voiceprint(embeddings: list[np.ndarray]) -> np.ndarray:
    """The enrolled voiceprint: L2-normalized mean of the normalized embeddings (Voiceprint.kt)."""
    mean = np.mean([unit(e) for e in embeddings], axis=0)
    return unit(mean)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(unit(a) @ unit(b))


def write_reference_bank(path: str | Path, rows: np.ndarray) -> None:
    """Write L2-normalized reference embeddings as the app's SVR1 binary asset."""
    rows = np.stack([unit(r) for r in rows]).astype("<f4")
    count, dim = rows.shape
    with open(path, "wb") as f:
        f.write(_MAGIC)
        f.write(struct.pack("<ii", count, dim))
        f.write(rows.tobytes())


def read_reference_bank(path: str | Path) -> np.ndarray:
    with open(path, "rb") as f:
        assert f.read(4) == _MAGIC, "not an SVR1 reference bank"
        count, dim = struct.unpack("<ii", f.read(8))
        return np.frombuffer(f.read(count * dim * 4), dtype="<f4").reshape(count, dim)
