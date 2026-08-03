// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

/**
 * The three tensor calls of the openWakeWord front-end, behind a seam so the buffer/window math
 * in [OpenWakeWordEngine] is pure and unit-testable without a model, and so the concrete runtime
 * (TensorFlow Lite on device, a fake in tests) is swappable. openWakeWord and LiveKit's
 * `livekit-wakeword` share this exact front-end (issue #388's sibling: replacing the sherpa
 * open-vocabulary spotter, which under-triggered on "Hey Sotto", with a phrase-trained model).
 *
 * All shapes and the sample rate come from the openWakeWord streaming contract:
 *   - 16 kHz mono float audio, stepped in 1280-sample (80 ms) hops.
 *   - The melspectrogram model is fed 1760 samples (the 1280 hop plus 480 samples of history)
 *     and returns 8 frames of 32 mel bins.
 *   - The embedding model consumes a 76-frame (760 ms) window of 32-bin mel and returns a
 *     96-dim embedding, advancing 8 frames (one hop) at a time.
 *   - The classifier consumes the last 16 embeddings (a 1.28 s window) and returns one
 *     probability in [0, 1].
 */
interface OwwTensorRuntime {
    /**
     * The melspectrogram model. openWakeWord's `x / 10 + 2` normalization is NOT applied here;
     * [OpenWakeWordEngine] applies it to the returned values before they reach [embedding].
     *
     * Arguments:
     *     samples: 1760 mono float samples at 16 kHz (the 1280-sample hop plus 480 of history).
     *
     * Returns: 8 mel frames, each of 32 bins (`out[frame][bin]`).
     */
    fun melspectrogram(samples: FloatArray): Array<FloatArray>

    /**
     * The shared speech-embedding model (Google `speech_embedding`, Apache-2.0).
     *
     * Arguments:
     *     window: 76 normalized mel frames of 32 bins each (`window[frame][bin]`).
     *
     * Returns: a 96-dim embedding.
     */
    fun embedding(window: Array<FloatArray>): FloatArray

    /**
     * The trained wake-word classifier head (the "Hey Sotto" model).
     *
     * Arguments:
     *     features: the last 16 embeddings of 96 dims each (`features[frame][dim]`).
     *
     * Returns: the wake probability in [0, 1].
     */
    fun classify(features: Array<FloatArray>): Float

    /** Release the native models. */
    fun close()
}
