# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device-parity mel front-end for the voice-match d-vector (issue #390).

Runs the app's bundled ``melspectrogram.tflite`` (the openWakeWord front-end already streaming
on-device for the wake word) to turn 16 kHz mono audio into the exact same 32-bin normalized mel
frames the phone produces (``x / 10 + 2``). Training the speaker d-vector on these features means
the phone feeds the d-vector model straight off its existing mel stream, with no new front-end and
guaranteed feature parity.
"""

from __future__ import annotations

import numpy as np
from ai_edge_litert.interpreter import Interpreter

MEL_BINS = 32
_MEL_FRAME_HOP = 160
_MEL_FRAME_CONTEXT = 3


class MelFront:
    def __init__(self, melspec_tflite: str):
        self._it = Interpreter(melspec_tflite)
        self._inp = self._it.get_input_details()[0]
        self._out = self._it.get_output_details()[0]
        self._n = -1

    def __call__(self, samples: np.ndarray) -> np.ndarray:
        """16 kHz mono float samples -> [frames, 32] normalized mel (x/10 + 2), matching the app."""
        samples = np.asarray(samples, dtype=np.float32)
        n = len(samples)
        if n != self._n:
            self._it.resize_tensor_input(self._inp["index"], [1, n])
            self._it.allocate_tensors()
            self._n = n
        self._it.set_tensor(self._inp["index"], samples.reshape(1, n))
        self._it.invoke()
        mel = self._it.get_tensor(self._out["index"])  # [1,1,frames,32]
        frames = mel.reshape(-1, MEL_BINS)
        return frames / 10.0 + 2.0


FIXED_FRAMES = 147
SILENCE_MEL = 2.0


class DvectorEmbedder:
    """The app's exact voice-match embedding path, in Python: 16 kHz audio -> device melspec ->
    fixed [147,32] window (phrase at the end, silence-padded) -> the trained d-vector TFLite."""

    def __init__(self, melspec_tflite: str, dvector_tflite: str):
        self._mel = MelFront(melspec_tflite)
        self._it = Interpreter(dvector_tflite)
        self._it.allocate_tensors()
        self._inp = self._it.get_input_details()[0]
        self._out = self._it.get_output_details()[0]

    def embed(self, samples: np.ndarray) -> np.ndarray:
        mel = self._mel(samples)
        t = mel.shape[0]
        buf = np.full((FIXED_FRAMES, MEL_BINS), SILENCE_MEL, dtype=np.float32)
        if t >= FIXED_FRAMES:
            buf[:] = mel[t - FIXED_FRAMES :]
        else:
            buf[FIXED_FRAMES - t :] = mel
        self._it.set_tensor(self._inp["index"], buf.reshape(1, FIXED_FRAMES, MEL_BINS))
        self._it.invoke()
        v = self._it.get_tensor(self._out["index"]).ravel()
        return v / (np.linalg.norm(v) + 1e-9)
