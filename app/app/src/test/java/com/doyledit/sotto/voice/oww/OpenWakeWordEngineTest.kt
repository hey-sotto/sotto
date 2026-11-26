// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A fake front-end that counts each tensor call and returns a scripted classifier score. Its
 * `require`s assert the exact shapes [OpenWakeWordEngine] feeds each model, so a wrong window or
 * buffer size fails here rather than silently on device.
 */
private class FakeOwwRuntime(private val scoreFor: (Int) -> Float = { 0f }) : OwwTensorRuntime {
    var melspecCalls = 0
    var embeddingCalls = 0
    var classifyCalls = 0

    override fun melspectrogram(samples: FloatArray): Array<FloatArray> {
        require(samples.size == OpenWakeWordEngine.MELSPEC_INPUT) { "melspec input ${samples.size}" }
        melspecCalls++
        return Array(MEL_FRAMES_PER_HOP) { FloatArray(OpenWakeWordEngine.MEL_BINS) }
    }

    override fun embedding(window: Array<FloatArray>): FloatArray {
        require(window.size == OpenWakeWordEngine.EMBED_WINDOW) { "embed window ${window.size}" }
        require(window.all { it.size == OpenWakeWordEngine.MEL_BINS }) { "embed frame width" }
        embeddingCalls++
        return FloatArray(EMBED_DIM)
    }

    override fun classify(features: Array<FloatArray>): Float {
        require(features.size == OpenWakeWordEngine.CLASSIFIER_WINDOW) { "clf window ${features.size}" }
        require(features.all { it.size == EMBED_DIM }) { "clf feature width" }
        return scoreFor(classifyCalls++)
    }

    override fun close() {
        // No native models to release in the fake.
    }

    companion object {
        const val MEL_FRAMES_PER_HOP = 8
        const val EMBED_DIM = 96
    }
}

class OpenWakeWordEngineTest {
    private val hop = OpenWakeWordEngine.HOP
    private val frame = 1600 // MicrophoneFrameSource delivers 100 ms frames

    @Test
    fun runsOneMelspecAndEmbeddingPerHop() {
        val runtime = FakeOwwRuntime()
        val engine = OpenWakeWordEngine(runtime)
        val hops = 20
        engine.accept(FloatArray(hops * hop))
        assertEquals(hops, runtime.melspecCalls)
        assertEquals(hops, runtime.embeddingCalls)
    }

    @Test
    fun classifiesOnlyOnceTheFeatureWindowIsFull() {
        val runtime = FakeOwwRuntime()
        val engine = OpenWakeWordEngine(runtime)
        val hops = 20
        engine.accept(FloatArray(hops * hop))
        // The classifier can only run once 16 embeddings exist, i.e. from the 16th hop on.
        assertEquals(hops - OpenWakeWordEngine.CLASSIFIER_WINDOW + 1, runtime.classifyCalls)
    }

    @Test
    fun rebuffers1600SampleFramesInto1280SampleHopsAcrossCalls() {
        val runtime = FakeOwwRuntime()
        val engine = OpenWakeWordEngine(runtime)
        val frames = 8
        repeat(frames) { engine.accept(FloatArray(frame)) }
        // Remainder carries across calls, so total hops = floor(total samples / hop).
        assertEquals(frames * frame / hop, runtime.melspecCalls)
    }

    @Test
    fun firesOnSustainedHighConfidence() {
        val runtime = FakeOwwRuntime(scoreFor = { 0.9f })
        val engine = OpenWakeWordEngine(runtime)
        // 40 hops is well past the 16-hop feature fill plus warm-up plus patience.
        val detected = engine.accept(FloatArray(40 * hop))
        assertEquals(OpenWakeWordEngine.DEFAULT_PHRASE, detected)
    }

    @Test
    fun staysSilentOnLowConfidence() {
        val runtime = FakeOwwRuntime(scoreFor = { 0.1f })
        val engine = OpenWakeWordEngine(runtime)
        assertNull(engine.accept(FloatArray(40 * hop)))
    }

    @Test
    fun resetClearsFeatureStateSoTheNextWindowRefills() {
        val runtime = FakeOwwRuntime()
        val engine = OpenWakeWordEngine(runtime)
        engine.accept(FloatArray(20 * hop))
        val before = runtime.classifyCalls
        engine.reset()
        // After reset the feature buffer is empty again, so the next 15 hops classify nothing.
        engine.accept(FloatArray(15 * hop))
        assertEquals(before, runtime.classifyCalls)
        // The 16th hop after reset resumes classification.
        engine.accept(FloatArray(hop))
        assertTrue(runtime.classifyCalls > before)
    }

    @Test
    fun reportsThePeakOfTheRunBehindADetection() {
        val runtime = FakeOwwRuntime(scoreFor = { index -> listOf(6 to 0.5f, 7 to 0.8f).toMap()[index] ?: 0f })
        val engine = OpenWakeWordEngine(runtime)
        assertEquals(OpenWakeWordEngine.DEFAULT_PHRASE, engine.accept(FloatArray(40 * hop)))
        assertEquals(0.8f, engine.lastDetectionPeak!!, 0f)
        assertEquals(OwwDetector.DEFAULT_THRESHOLD, engine.threshold!!, 0f)
    }

    @Test
    fun reportsANearMissOnceAndThenNothing() {
        val runtime = FakeOwwRuntime(scoreFor = { if (it in 6..8) 0.2f else 0f })
        val engine = OpenWakeWordEngine(runtime)
        assertNull(engine.accept(FloatArray(40 * hop)))
        assertEquals(0.2f, engine.takeNearMissPeak()!!, 0f)
        assertNull(engine.takeNearMissPeak())
    }
}
