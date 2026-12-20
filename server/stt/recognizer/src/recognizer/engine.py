# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The recognizer engine boundary and the sherpa-onnx Parakeet implementation."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import numpy as np
import sherpa_onnx


class Engine(Protocol):
    """What the service needs from a recognizer. Tests inject a fake."""

    loaded: bool

    def transcribe(self, samples: np.ndarray, rate: int) -> str:
        """Decode mono int16 ``samples`` at ``rate`` Hz and return the text."""
        ...


def _pick(model_dir: Path, stem: str) -> Path:
    for name in (f"{stem}.int8.onnx", f"{stem}.onnx"):
        if (model_dir / name).is_file():
            return model_dir / name
    raise FileNotFoundError(f"model file {stem} not found in the model directory")


class SherpaEngine:
    """Parakeet TDT 0.6B v2 (int8) as a resident sherpa-onnx offline transducer."""

    def __init__(self, model_dir: Path, threads: int) -> None:
        self._model_dir = model_dir
        self._threads = threads
        self._recognizer: sherpa_onnx.OfflineRecognizer | None = None
        self.loaded = False

    def load(self) -> None:
        """Load the model once. Blocking; call it from the worker thread."""
        d = self._model_dir
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(_pick(d, "encoder")),
            decoder=str(_pick(d, "decoder")),
            joiner=str(_pick(d, "joiner")),
            tokens=str(d / "tokens.txt"),
            num_threads=self._threads,
            sample_rate=16000,
            feature_dim=80,
            decoding_method="greedy_search",
            model_type="nemo_transducer",
        )
        self.loaded = True

    def transcribe(self, samples: np.ndarray, rate: int) -> str:
        """Decode one utterance. sherpa-onnx resamples to the model rate itself."""
        assert self._recognizer is not None
        stream = self._recognizer.create_stream()
        stream.accept_waveform(rate, samples.astype(np.float32) / 32768.0)
        self._recognizer.decode_stream(stream)
        return str(stream.result.text).strip()
