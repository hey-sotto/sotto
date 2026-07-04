// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.onCompletion
import kotlinx.coroutines.flow.onStart
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for [PushToTalkViewModel], the push-to-talk capture state machine, driven
 * with a fake mic and a fake uplink. These are the `test:ci` assertions from
 * docs/specs/audio.md section 4: the press opens capture, releasing the button closes
 * the uplink body (there is no separate "done" message), a sub-200 ms tap is discarded
 * as a false trigger with no request sent, the 30 s hard cap auto-endpoints, and a
 * barge-in cancel aborts the in-flight upload.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PushToTalkViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeMic : AudioFrameSource {
        val frames = Channel<ByteArray>(Channel.UNLIMITED)

        /** True while the capture flow is being collected: the microphone is open. */
        var active = false
            private set

        override fun frames(): Flow<ByteArray> =
            frames
                .receiveAsFlow()
                .onStart { active = true }
                .onCompletion { active = false }

        suspend fun emitFrames(count: Int) {
            repeat(count) { frames.send(ByteArray(FRAME_BYTES)) }
        }
    }

    private class FakeUplink(
        private val result: Transcript = Transcript("set a timer for ten minutes", "en", 1.9),
        private val fail: Throwable? = null,
        private val failBeforeBodyCloses: Boolean = false,
    ) : AudioUploadClient {
        var callCount = 0
        val received = mutableListOf<ByteArray>()
        val started = CompletableDeferred<Unit>()

        override suspend fun transcribe(frames: Flow<ByteArray>): Transcript {
            callCount++
            started.complete(Unit)
            // A real client can fail mid-stream (503, 415, dropped link) before the
            // button is released and the body drains; model that without collecting.
            if (failBeforeBodyCloses) throw fail ?: error("uplink failed")
            frames.collect { received += it }
            fail?.let { throw it }
            return result
        }
    }

    private companion object {
        const val FRAME_BYTES = 40
    }

    @Test
    fun pressStartsCapturingAndReleaseYieldsTheTranscript() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink()
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            assertEquals(PushToTalkPhase.Listening, viewModel.state.value.phase)

            // Cross the 200 ms gate (10 frames) so the uplink opens, then stream more live.
            mic.emitFrames(15)
            runCurrent()
            assertEquals(1, uplink.callCount)
            assertEquals(PushToTalkPhase.Listening, viewModel.state.value.phase)

            viewModel.onIntent(PushToTalkIntent.Release)
            advanceUntilIdle()

            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertEquals("set a timer for ten minutes", viewModel.state.value.transcript)
            assertEquals(15, uplink.received.size)
            assertNull(viewModel.state.value.error)
        }

    @Test
    fun subMinimumTapIsDiscardedWithNoRequest() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink()
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            mic.emitFrames(5) // 100 ms, below the 200 ms minimum
            runCurrent()
            viewModel.onIntent(PushToTalkIntent.Release)
            advanceUntilIdle()

            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertEquals(0, uplink.callCount)
            assertNull(viewModel.state.value.transcript)
        }

    @Test
    fun thirtySecondCapAutoEndpointsWithoutRelease() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink()
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            mic.emitFrames(MAX_UTTERANCE_FRAMES) // 30 s, the hard cap
            advanceUntilIdle()

            // No Release intent was sent; the cap closed the body on its own.
            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertEquals(1, uplink.callCount)
            assertEquals(MAX_UTTERANCE_FRAMES, uplink.received.size)
            assertEquals("set a timer for ten minutes", viewModel.state.value.transcript)
        }

    @Test
    fun uplinkFailureSurfacesAnErrorAndReturnsToIdle() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink(fail = IllegalStateException("model not loaded"))
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            mic.emitFrames(12)
            runCurrent()
            viewModel.onIntent(PushToTalkIntent.Release)
            advanceUntilIdle()

            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertNull(viewModel.state.value.transcript)
            assertEquals("model not loaded", viewModel.state.value.error)
        }

    @Test
    fun uplinkFailureMidStreamStopsCaptureAndDoesNotWedge() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink(fail = IllegalStateException("model not loaded"), failBeforeBodyCloses = true)
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            mic.emitFrames(12) // opens the gate; the upload starts and fails at once
            advanceUntilIdle()

            // The button was never released, yet the failed turn must abort on its own:
            // the microphone is released and the machine is left reusable, not wedged.
            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertEquals("model not loaded", viewModel.state.value.error)
            assertNull(viewModel.state.value.transcript)
            assertFalse(mic.active)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            assertEquals(PushToTalkPhase.Listening, viewModel.state.value.phase)
        }

    @Test
    fun cancelAbortsTheInFlightTurnWithNoTranscript() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink()
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Press)
            runCurrent()
            mic.emitFrames(12)
            runCurrent()
            assertTrue(uplink.started.isCompleted)

            viewModel.onIntent(PushToTalkIntent.Cancel)
            advanceUntilIdle()

            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertNull(viewModel.state.value.transcript)
            assertNull(viewModel.state.value.error)
        }

    @Test
    fun releaseWhileIdleIsIgnored() =
        runTest(dispatcher) {
            val mic = FakeMic()
            val uplink = FakeUplink()
            val viewModel = PushToTalkViewModel(mic, uplink)

            viewModel.onIntent(PushToTalkIntent.Release)
            advanceUntilIdle()

            assertEquals(PushToTalkPhase.Idle, viewModel.state.value.phase)
            assertEquals(0, uplink.callCount)
        }
}
