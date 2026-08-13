# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Convert the livekit-wakeword ONNX classifier to TFLite and verify numerical parity.

The on-device wake word runs the openWakeWord front-end (melspectrogram + Google speech
embedding) plus a phrase-trained classifier. `livekit-wakeword export` emits the classifier
as ONNX; the phone runs TFLite (so it coexists with sherpa's bundled onnxruntime without a
duplicate native library). This converts the classifier and proves the TFLite stack matches
the ONNX training stack, then stages all three models into the app's assets.

Run inside a venv with: onnx2tf, tensorflow, onnxruntime, ai-edge-litert, openwakeword, scipy.

Arguments (positional):
    classifier_onnx: Path to the exported hey_sotto.onnx.
    assets_dir: The app's assets/oww directory to stage the three .tflite models into.
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import tempfile

import numpy as np
import onnxruntime as ort
import openwakeword
from ai_edge_litert.interpreter import Interpreter
from scipy.io import wavfile

HOP, HISTORY, EMBED_WINDOW, MEL_BINS, CLF_WINDOW, EMBED_DIM = 1280, 480, 76, 32, 16, 96


def _oww_models() -> str:
    return os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")


def convert_classifier(classifier_onnx: str, out_dir: str) -> str:
    """Convert the ONNX classifier to a float32 .tflite, keeping the (1, 16, 96) input layout.

    Arguments:
        classifier_onnx: Path to the exported ONNX classifier.
        out_dir: Directory onnx2tf writes into.

    Returns:
        Path to the float32 .tflite.
    """
    # -kat keeps the named input's layout; without it onnx2tf transposes (1,16,96) -> (1,96,16).
    subprocess.run(
        ["onnx2tf", "-i", classifier_onnx, "-o", out_dir, "-kat", "embeddings"],
        check=True,
    )
    return os.path.join(out_dir, "hey_sotto_float32.tflite")


def _tflite(path: str) -> Interpreter:
    interpreter = Interpreter(model_path=path)
    interpreter.allocate_tensors()
    return interpreter


def verify_parity(classifier_onnx: str, classifier_tflite: str) -> None:
    """Assert the TFLite front-end and converted classifier match the ONNX reference.

    Raises AssertionError if any stage diverges beyond tolerance, or if a real positive clip
    does not fire through the TFLite pipeline.
    """
    oww = _oww_models()
    lk = os.path.join(os.path.dirname(__import__("livekit.wakeword", fromlist=["x"]).__file__), "resources")

    mel_o = ort.InferenceSession(f"{lk}/melspectrogram.onnx", providers=["CPUExecutionProvider"])
    emb_o = ort.InferenceSession(f"{lk}/embedding_model.onnx", providers=["CPUExecutionProvider"])
    clf_o = ort.InferenceSession(classifier_onnx, providers=["CPUExecutionProvider"])
    mel_t, emb_t, clf_t = (_tflite(f"{oww}/melspectrogram.tflite"), _tflite(f"{oww}/embedding_model.tflite"), _tflite(classifier_tflite))

    def mel_onnx(x):
        return mel_o.run(None, {"input": x.reshape(1, -1).astype(np.float32)})[0].reshape(-1, MEL_BINS)

    def mel_tfl(x):
        d = mel_t.get_input_details()[0]
        mel_t.resize_tensor_input(d["index"], [1, x.size])
        mel_t.allocate_tensors()
        mel_t.set_tensor(d["index"], x.reshape(1, -1).astype(np.float32))
        mel_t.invoke()
        return mel_t.get_tensor(mel_t.get_output_details()[0]["index"]).reshape(-1, MEL_BINS)

    def emb_onnx(w):
        return emb_o.run(None, {"input_1": w.reshape(1, EMBED_WINDOW, MEL_BINS, 1).astype(np.float32)})[0].reshape(EMBED_DIM)

    def emb_tfl(w):
        d = emb_t.get_input_details()[0]
        emb_t.set_tensor(d["index"], w.reshape(1, EMBED_WINDOW, MEL_BINS, 1).astype(np.float32))
        emb_t.invoke()
        return emb_t.get_tensor(emb_t.get_output_details()[0]["index"]).reshape(EMBED_DIM)

    def clf_onnx(f):
        return float(clf_o.run(None, {"embeddings": f.reshape(1, CLF_WINDOW, EMBED_DIM).astype(np.float32)})[0].reshape(-1)[0])

    def clf_tfl(f):
        d = clf_t.get_input_details()[0]
        clf_t.set_tensor(d["index"], f.reshape(1, CLF_WINDOW, EMBED_DIM).astype(np.float32))
        clf_t.invoke()
        return float(clf_t.get_tensor(clf_t.get_output_details()[0]["index"]).reshape(-1)[0])

    rng = np.random.RandomState(0)
    assert np.abs(mel_onnx(rng.randn(1760)) - mel_tfl(rng.randn(1760))).max() < 1e-3, "melspec parity"
    assert np.abs(emb_onnx(rng.randn(EMBED_WINDOW, MEL_BINS)) - emb_tfl(rng.randn(EMBED_WINDOW, MEL_BINS))).max() < 1e-3, "embedding parity"
    f = rng.randn(CLF_WINDOW, EMBED_DIM)
    assert abs(clf_onnx(f) - clf_tfl(f)) < 1e-4, "classifier parity"

    def pipeline(audio):
        melbuf = [np.ones(MEL_BINS, np.float32) for _ in range(EMBED_WINDOW)]
        feat, hist, scores = [], np.zeros(HISTORY, np.float32), []
        for i in range(len(audio) // HOP):
            hop = audio[i * HOP : (i + 1) * HOP]
            for fr in mel_tfl(np.concatenate([hist, hop])):
                melbuf.append(fr / 10.0 + 2.0)
                melbuf = melbuf[-EMBED_WINDOW:]
            hist = hop[-HISTORY:]
            feat.append(emb_tfl(np.stack(melbuf[-EMBED_WINDOW:])))
            feat = feat[-CLF_WINDOW:]
            if len(feat) == CLF_WINDOW:
                scores.append(clf_tfl(np.stack(feat)))
        return max(scores) if scores else 0.0

    clips = [p for p in sorted(glob.glob("./data/hey_sotto/positive_train/clip_*.wav")) if "_r" not in p][:5]
    for clip in clips:
        _, audio = wavfile.read(clip)
        audio = (audio[:, 0] if audio.ndim > 1 else audio).astype(np.float32) / 32768.0
        padded = np.concatenate([np.zeros(20000, np.float32), audio, np.zeros(6000, np.float32)])
        score = pipeline(padded)
        assert score >= 0.5, f"positive {os.path.basename(clip)} scored {score:.3f} (< 0.5)"
        print(f"  positive {os.path.basename(clip)}: {score:.3f}")
    print("Parity verified: TFLite stack matches ONNX, positives fire.")


def main() -> None:
    classifier_onnx, assets_dir = sys.argv[1], sys.argv[2]
    with tempfile.TemporaryDirectory() as tmp:
        tflite = convert_classifier(classifier_onnx, tmp)
        verify_parity(classifier_onnx, tflite)
        os.makedirs(assets_dir, exist_ok=True)
        oww = _oww_models()
        for src, dst in [
            (f"{oww}/melspectrogram.tflite", "melspectrogram.tflite"),
            (f"{oww}/embedding_model.tflite", "embedding_model.tflite"),
            (tflite, "hey_sotto.tflite"),
        ]:
            with open(src, "rb") as fsrc, open(os.path.join(assets_dir, dst), "wb") as fdst:
                fdst.write(fsrc.read())
        print(f"Staged 3 models into {assets_dir}")


if __name__ == "__main__":
    main()
