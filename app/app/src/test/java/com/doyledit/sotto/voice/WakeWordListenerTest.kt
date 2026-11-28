// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.doyledit.sotto.diagnostics.DiagnosticsEvent
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import com.doyledit.sotto.diagnostics.WakeEvent
import com.doyledit.sotto.diagnostics.WakeKind
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.onCompletion
import kotlinx.coroutines.flow.onStart
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [WakeWordListener], the phone's always-listening hotword loop (issue #288,
 * part of the voice-invocation epic #282). They drive the listener against a fake microphone
 * and a fake spotter, asserting: a spotted phrase becomes one detection, a repeat inside the
 * refractory window is suppressed while a later one is not, every spot resets the spotter,
 * pausing releases the microphone and resuming reopens it, and a spotter that cannot load or
 * a microphone that fails reports an error instead of spinning.
 *
 * They run on an [UnconfinedTestDispatcher] (the convention in this module's coroutine tests)
 * so a captured frame reaches the listener eagerly, with no time to advance.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WakeWordListenerTest {
    /** A frame the fake spotter hears as the wake phrase; anything else is silence. */
    private val wake = floatArrayOf(1f)
    private val quiet = floatArrayOf(0f)

    private class FakeMicrophone(
        private val failure: Throwable? = null,
    ) : AudioFrameSource {
        private val captured = MutableSharedFlow<FloatArray>()

        var opens: Int = 0
            private set

        var closes: Int = 0
            private set

        override fun frames(): Flow<FloatArray> =
            when (failure) {
                null -> captured.onStart { opens++ }.onCompletion { closes++ }
                else -> flow { throw failure }
            }

        suspend fun capture(frame: FloatArray) = captured.emit(frame)
    }

    private class FakeSpotter : WakeWordEngine {
        var resets: Int = 0
            private set

        var closed: Boolean = false
            private set

        override fun accept(samples: FloatArray): String? = if (samples.firstOrNull() == 1f) KEYWORD else null

        override fun reset() {
            resets++
        }

        override fun close() {
            closed = true
        }
    }

    private class Fixture {
        val microphone = FakeMicrophone()
        val spotter = FakeSpotter()
        var now: Long = 0L
        val detections = mutableListOf<WakeWordDetection>()

        fun listener(): WakeWordListener =
            WakeWordListener(
                source = microphone,
                engineFactory = { spotter },
                refractoryMillis = REFRACTORY_MILLIS,
                clock = { now },
            )
    }

    @Test
    fun `a spotted phrase becomes one detection`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }

            fixture.now = 1_000
            fixture.microphone.capture(quiet)
            fixture.microphone.capture(wake)

            assertEquals(listOf(KEYWORD), fixture.detections.map { it.keyword })
            assertEquals(listOf(1_000L), fixture.detections.map { it.atMillis })
            assertTrue(listener.state.value.listening)
            assertNull(listener.state.value.error)
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    @Test
    fun `a repeat inside the refractory window is suppressed and a later one is not`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }

            fixture.now = 1_000
            fixture.microphone.capture(wake)
            fixture.now = 1_000 + REFRACTORY_MILLIS - 1
            fixture.microphone.capture(wake)
            fixture.now = 1_000 + REFRACTORY_MILLIS
            fixture.microphone.capture(wake)

            assertEquals(listOf(1_000L, 1_000 + REFRACTORY_MILLIS), fixture.detections.map { it.atMillis })
            // Every spot resets the spotter, including the suppressed one, so a stale partial
            // cannot re-report the phrase frame after frame.
            assertEquals(3, fixture.spotter.resets)
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    @Test
    fun `pausing releases the microphone and resuming reopens it`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }
            assertEquals(1, fixture.microphone.opens)

            listener.pause()

            assertEquals(1, fixture.microphone.closes)
            assertTrue(listener.state.value.paused)
            assertFalse(listener.state.value.listening)

            // Nothing captured while another part of the app owns the microphone can fire.
            fixture.microphone.capture(wake)
            assertTrue(fixture.detections.isEmpty())

            listener.resume()

            assertEquals(2, fixture.microphone.opens)
            assertTrue(listener.state.value.listening)

            fixture.now = 5_000
            fixture.microphone.capture(wake)
            assertEquals(listOf(KEYWORD), fixture.detections.map { it.keyword })
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    @Test
    fun `a spotter that cannot load reports an error and never opens the microphone`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener =
                WakeWordListener(
                    source = fixture.microphone,
                    engineFactory = { error("missing asset: kws-en/tokens.txt") },
                    clock = { fixture.now },
                )

            listener.run()

            assertNotNull(listener.state.value.error)
            assertFalse(listener.state.value.listening)
            assertEquals(0, fixture.microphone.opens)
        }

    @Test
    fun `a microphone failure ends the run and releases the spotter`() =
        runTest(UnconfinedTestDispatcher()) {
            val spotter = FakeSpotter()
            val listener =
                WakeWordListener(
                    source = FakeMicrophone(failure = SecurityException("microphone denied")),
                    engineFactory = { spotter },
                )

            // No cancellation: the loop gives up on its own rather than spinning, which is what
            // lets the service stop itself instead of holding a microphone notification.
            listener.run()

            assertNotNull(listener.state.value.error)
            assertFalse(listener.state.value.listening)
            assertTrue(spotter.closed)
        }

    @Test
    fun `a later run clears the previous error before it loads the spotter`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            var failNext = true
            var errorAtLoad: String? = "never loaded"
            lateinit var listener: WakeWordListener
            listener =
                WakeWordListener(
                    source = fixture.microphone,
                    engineFactory = {
                        // Loading the model is slow native work, so anything watching the state
                        // while it runs must already see a clean slate, not the last failure.
                        errorAtLoad = listener.state.value.error
                        if (failNext) error("missing asset: kws-en/keywords.txt") else fixture.spotter
                    },
                    clock = { fixture.now },
                )
            listener.run()
            assertNotNull(listener.state.value.error)

            failNext = false
            val run = launch { listener.run() }

            assertNull(errorAtLoad)
            assertNull(listener.state.value.error)
            assertTrue(listener.state.value.listening)
            run.cancelAndJoin()
        }

    @Test
    fun `a second run waits for the live one to release rather than opening a second microphone`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val run1 = launch { listener.run() }
            assertEquals(1, fixture.microphone.opens)

            // A second start while the first is live does not open a second microphone; it waits
            // on the run lock (the old behavior refused it outright and left a re-arm dead).
            val run2 = launch { listener.run() }
            assertEquals(1, fixture.microphone.opens)
            assertFalse(fixture.spotter.closed)

            // Once the first releases, the waiter arms with a fresh microphone (a real re-arm).
            run1.cancelAndJoin()
            assertEquals(2, fixture.microphone.opens)

            run2.cancelAndJoin()
        }

    @Test
    fun `resuming while already listening does not reopen the microphone`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val run = launch { listener.run() }

            listener.resume()

            assertEquals(1, fixture.microphone.opens)
            run.cancelAndJoin()
        }

    @Test
    fun `pauseAndAwait returns only once the microphone is released`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val run = launch { listener.run() }

            listener.pauseAndAwait()

            assertEquals(1, fixture.microphone.closes)
            assertFalse(listener.state.value.listening)
            run.cancelAndJoin()
        }

    @Test
    fun `pauseAndAwait on a loop that is not running returns at once`() =
        runTest(UnconfinedTestDispatcher()) {
            val listener = Fixture().listener()

            listener.pauseAndAwait()

            assertFalse(listener.state.value.listening)
        }

    @Test
    fun `cancelling the run closes the spotter and the microphone`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener = fixture.listener()
            val run = launch { listener.run() }

            run.cancelAndJoin()

            assertTrue(fixture.spotter.closed)
            assertEquals(1, fixture.microphone.closes)
            assertFalse(listener.state.value.listening)
        }

    @Test
    fun `a detection the gate rejects is suppressed`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val listener =
                WakeWordListener(
                    source = fixture.microphone,
                    engineFactory = { fixture.spotter },
                    gateFactory = { WakeGate { false } },
                    refractoryMillis = REFRACTORY_MILLIS,
                    clock = { fixture.now },
                )
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }

            fixture.now = 1_000
            fixture.microphone.capture(wake)

            assertTrue(fixture.detections.isEmpty())
            // The spotter is still reset, so a rejected phrase does not re-report frame after frame.
            assertEquals(1, fixture.spotter.resets)
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    @Test
    fun `a gate rejection does not consume the refractory window`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            var admit = false
            val listener =
                WakeWordListener(
                    source = fixture.microphone,
                    engineFactory = { fixture.spotter },
                    gateFactory = { WakeGate { admit } },
                    refractoryMillis = REFRACTORY_MILLIS,
                    clock = { fixture.now },
                )
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }

            fixture.now = 1_000
            fixture.microphone.capture(wake) // rejected: the refractory window never starts
            admit = true
            fixture.now = 1_001
            fixture.microphone.capture(wake) // admitted, though it is well inside the window

            assertEquals(listOf(1_001L), fixture.detections.map { it.atMillis })
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    /** A spotter that scores: it names the peak behind a detection and any near miss since the last take. */
    private class ScoringSpotter(
        private val peak: Float = 0.6f,
        override val threshold: Float? = 0.3f,
    ) : WakeWordEngine {
        var nearMiss: Float? = null
        override val lastDetectionPeak: Float? get() = peak

        override fun accept(samples: FloatArray): String? = if (samples.firstOrNull() == 1f) KEYWORD else null

        override fun takeNearMissPeak(): Float? = nearMiss.also { nearMiss = null }

        override fun reset() = Unit

        override fun close() = Unit
    }

    private class ScoringGate(private val allowed: Boolean, override val lastScore: Float?) : WakeGate {
        override fun allow(window: FloatArray): Boolean = allowed
    }

    private fun scoringListener(
        fixture: Fixture,
        spotter: WakeWordEngine,
        log: RecordingDiagnosticsLog,
        gate: WakeGate = WakeGate.ALLOW_ALL,
    ) = WakeWordListener(
        source = fixture.microphone,
        engineFactory = { spotter },
        gateFactory = { gate },
        refractoryMillis = REFRACTORY_MILLIS,
        clock = { fixture.now },
        diagnostics = log,
    )

    private fun List<DiagnosticsEvent>.wakes() = filterIsInstance<WakeEvent>()

    @Test
    fun `an accepted wake records the peak and the threshold and still emits the detection`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val listener = scoringListener(fixture, ScoringSpotter(), log, ScoringGate(true, 0.8f))
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }

            fixture.now = 1_000
            fixture.microphone.capture(wake)

            val event = log.events.wakes().single()
            assertEquals(WakeKind.ACCEPTED, event.kind)
            assertEquals(1_000L, event.atMillis)
            assertEquals(0.6f, event.peakScore, 0f)
            assertEquals(0.3f, event.threshold, 0f)
            assertEquals(0.8f, event.matchScore!!, 0f)
            assertEquals(1, fixture.detections.size)
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    @Test
    fun `a gate rejection records the match score and emits no detection`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val listener = scoringListener(fixture, ScoringSpotter(), log, ScoringGate(false, 0.2f))
            val collector = launch { listener.detections.toList(fixture.detections) }
            val run = launch { listener.run() }

            fixture.microphone.capture(wake)

            val event = log.events.wakes().single()
            assertEquals(WakeKind.VOICE_MATCH_REJECTED, event.kind)
            assertEquals(0.2f, event.matchScore!!, 0f)
            assertTrue(fixture.detections.isEmpty())
            run.cancelAndJoin()
            collector.cancelAndJoin()
        }

    @Test
    fun `a near miss is recorded and at most one per two seconds`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val spotter = ScoringSpotter()
            val listener = scoringListener(fixture, spotter, log)
            val run = launch { listener.run() }

            fixture.now = 10_000
            spotter.nearMiss = 0.2f
            fixture.microphone.capture(quiet)
            fixture.now = 11_000
            spotter.nearMiss = 0.15f
            fixture.microphone.capture(quiet)
            fixture.now = 12_000
            spotter.nearMiss = 0.12f
            fixture.microphone.capture(quiet)

            val events = log.events.wakes()
            assertEquals(listOf(10_000L, 12_000L), events.map { it.atMillis })
            assertTrue(events.all { it.kind == WakeKind.NEAR_MISS })
            assertEquals(0.2f, events[0].peakScore, 0f)
            assertNull(events[0].matchScore)
            run.cancelAndJoin()
        }

    @Test
    fun `a refused near miss is kept and the largest of the window is recorded later`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val spotter = ScoringSpotter()
            val listener = scoringListener(fixture, spotter, log)
            val run = launch { listener.run() }

            fixture.now = 10_000
            spotter.nearMiss = 0.11f
            fixture.microphone.capture(quiet)
            fixture.now = 11_500
            spotter.nearMiss = 0.25f
            fixture.microphone.capture(quiet)
            fixture.now = 12_000
            fixture.microphone.capture(quiet)

            val events = log.events.wakes()
            assertEquals(listOf(10_000L, 12_000L), events.map { it.atMillis })
            assertEquals(listOf(0.11f, 0.25f), events.map { it.peakScore })
            run.cancelAndJoin()
        }

    @Test
    fun `a held near miss is recorded when the listener stands by`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val spotter = ScoringSpotter()
            val listener = scoringListener(fixture, spotter, log)
            val run = launch { listener.run() }

            fixture.now = 10_000
            spotter.nearMiss = 0.11f
            fixture.microphone.capture(quiet)
            fixture.now = 11_500
            spotter.nearMiss = 0.25f
            fixture.microphone.capture(quiet)
            fixture.now = 11_900
            listener.pause()

            assertEquals(listOf(0.11f, 0.25f), log.events.wakes().map { it.peakScore })
            run.cancelAndJoin()
        }

    @Test
    fun `a near miss held when the log is cleared is not recorded afterwards`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val spotter = ScoringSpotter()
            val listener = scoringListener(fixture, spotter, log)
            val run = launch { listener.run() }

            fixture.now = 10_000
            spotter.nearMiss = 0.11f
            fixture.microphone.capture(quiet)
            fixture.now = 10_500
            spotter.nearMiss = 0.25f
            fixture.microphone.capture(quiet)
            log.clear()
            fixture.now = 10_900
            listener.pause()

            assertTrue(log.events.wakes().isEmpty())
            run.cancelAndJoin()
        }

    @Test
    fun `a pre-clear held near miss does not merge into a later one`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val spotter = ScoringSpotter()
            val listener = scoringListener(fixture, spotter, log)
            val run = launch { listener.run() }

            fixture.now = 10_000
            spotter.nearMiss = 0.11f
            fixture.microphone.capture(quiet)
            fixture.now = 10_500
            spotter.nearMiss = 0.25f
            fixture.microphone.capture(quiet)
            log.clear()
            fixture.now = 12_500
            spotter.nearMiss = 0.12f
            fixture.microphone.capture(quiet)

            assertEquals(listOf(0.12f), log.events.wakes().map { it.peakScore })
            run.cancelAndJoin()
        }

    @Test
    fun `a spotter that does not score records nothing`() =
        runTest(UnconfinedTestDispatcher()) {
            val fixture = Fixture()
            val log = RecordingDiagnosticsLog()
            val listener = scoringListener(fixture, FakeSpotter(), log)
            val run = launch { listener.run() }

            fixture.microphone.capture(wake)

            assertTrue(log.events.isEmpty())
            run.cancelAndJoin()
        }

    private companion object {
        const val KEYWORD = "HEY SOTTO"
        const val REFRACTORY_MILLIS = 2_000L
    }
}
