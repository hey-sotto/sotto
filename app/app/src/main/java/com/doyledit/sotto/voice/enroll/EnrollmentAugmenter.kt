// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import java.util.Random
import kotlin.math.exp
import kotlin.math.sqrt

/**
 * Cheap, self-contained audio augmentation for enrollment (issue #390): given a captured "Hey
 * Sotto" it produces a realistically degraded variant, a short synthetic-reverb room impulse plus
 * mild broadband noise plus a gentle low-pass (a phone-in-a-room capture). No datasets are bundled;
 * the impulse response is generated, and the noise is drawn from the injected [random].
 *
 * The point (validated on real clips, and matching how "Hey Siri" scores against a *set* of vectors
 * rather than one averaged voiceprint): enroll the owner's clean utterances *and* a couple of these
 * variants as a set, so a wake in a noisy room still matches one of them. It is deliberately mild;
 * heavy augmentation drags the enrolled voice off itself and rejects the owner in a quiet room.
 *
 * Pure and framework-free (no Android), so the DSP is unit-tested with a seeded [random].
 *
 * Arguments:
 *     random: The randomness source; seed it in tests for determinism.
 */
class EnrollmentAugmenter(
    private val random: Random = Random(),
) {
    /**
     * Produce one augmented variant of [samples] (16 kHz mono float audio).
     */
    fun augment(samples: FloatArray): FloatArray {
        if (samples.isEmpty()) return samples
        val reverbed = reverb(samples)
        val noised = addNoise(reverbed, snrDb = SNR_MIN + random.nextFloat() * (SNR_MAX - SNR_MIN))
        val filtered = lowPass(noised, alpha = LOWPASS_ALPHA)
        return normalizePeak(filtered, target = PEAK_MIN + random.nextFloat() * (PEAK_MAX - PEAK_MIN))
    }

    // A synthetic room impulse: the direct sound, a few random early reflections, and an
    // exponential decay tail. Convolved with the utterance and trimmed to its length.
    private fun reverb(x: FloatArray): FloatArray {
        val ir = FloatArray(IR_LEN)
        ir[0] = 1f
        repeat(2 + random.nextInt(3)) { ir[1 + random.nextInt(IR_LEN - 1)] += (random.nextFloat() - 0.5f) * 0.5f }
        val tau = SAMPLE_RATE * (DECAY_MIN + random.nextFloat() * (DECAY_MAX - DECAY_MIN))
        for (i in ir.indices) ir[i] *= exp(-i / tau).toFloat()
        val out = FloatArray(x.size)
        for (n in x.indices) {
            var acc = 0f
            var k = 0
            val limit = minOf(IR_LEN, n + 1)
            while (k < limit) {
                acc += x[n - k] * ir[k]
                k++
            }
            out[n] = acc
        }
        return out
    }

    private fun addNoise(
        x: FloatArray,
        snrDb: Float,
    ): FloatArray {
        var power = 0f
        for (s in x) power += s * s
        power = power / x.size + 1e-9f
        val noisePower = power / Math.pow(10.0, (snrDb / 10.0)).toFloat()
        val scale = sqrt(noisePower)
        return FloatArray(x.size) { x[it] + random.nextGaussian().toFloat() * scale }
    }

    // A one-pole low-pass: cheap, and its exact shape does not matter, only that it dulls the highs
    // the way a phone mic path does.
    private fun lowPass(
        x: FloatArray,
        alpha: Float,
    ): FloatArray {
        val out = FloatArray(x.size)
        var prev = 0f
        for (i in x.indices) {
            prev += alpha * (x[i] - prev)
            out[i] = prev
        }
        return out
    }

    private fun normalizePeak(
        x: FloatArray,
        target: Float,
    ): FloatArray {
        var peak = 0f
        for (s in x) peak = maxOf(peak, kotlin.math.abs(s))
        if (peak == 0f) return x
        val gain = target / peak
        return FloatArray(x.size) { x[it] * gain }
    }

    private companion object {
        const val SAMPLE_RATE = 16_000

        /** Impulse-response length: ~120 ms of reverb tail. */
        const val IR_LEN = 1_920

        const val DECAY_MIN = 0.02f
        const val DECAY_MAX = 0.06f
        const val SNR_MIN = 15f
        const val SNR_MAX = 28f
        const val PEAK_MIN = 0.4f
        const val PEAK_MAX = 0.9f

        /** One-pole coefficient for a ~7 kHz low-pass at 16 kHz. */
        const val LOWPASS_ALPHA = 0.82f
    }
}
