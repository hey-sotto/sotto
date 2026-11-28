// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Who holds the microphone while the app is on and off screen: the app's capture or the always-on
 * wake listener. The mic is exclusive, so every handover awaits the other side's recorder.
 */
class AppMicPolicyTest {
    private val events = mutableListOf<String>()

    // A recorder takes a moment to close, as on a device; the fakes suspend on virtual time.
    private fun policy(
        armed: Boolean = true,
        wakeReleaseMs: Long = 50,
    ) = AppMicPolicy(
        pauseAndAwait = {
            events += "pause"
            delay(wakeReleaseMs)
            events += "wake recorder closed"
        },
        resume = { events += "resume" },
        armed = { armed },
    )

    private val voiceRecorderCloses: suspend () -> Unit = {
        delay(30)
        events += "voice recorder closed"
    }

    private fun inputs(
        voiceMode: Boolean = false,
        listening: Boolean = false,
        overlay: Boolean = false,
        onScreen: Boolean = true,
    ) = AppMicInputs(voiceMode, listening, overlay, onScreen)

    @Test
    fun leavingTheScreenHandsTheMicToTheWakeListenerOnceTheVoiceRecorderIsClosed() =
        runTest {
            policy().settle(inputs(voiceMode = true, onScreen = false), voiceRecorderCloses)

            assertEquals(listOf("voice recorder closed", "resume"), events)
        }

    @Test
    fun returningToTheScreenPausesTheListenerAndAwaitsItsRecorderBeforeCapture() =
        runTest {
            val policy = policy()
            policy.settle(inputs(voiceMode = true, onScreen = false), voiceRecorderCloses)
            events.clear()

            policy.settle(inputs(voiceMode = true, onScreen = true), voiceRecorderCloses)
            policy.beforeCapture(overlayActive = false)
            events += "capture"

            assertEquals(
                listOf("pause", "wake recorder closed", "pause", "wake recorder closed", "capture"),
                events,
            )
        }

    @Test
    fun anUnarmedWakeWordResumesNothingWhileAway() =
        runTest {
            policy(armed = false).settle(inputs(voiceMode = true, onScreen = false), voiceRecorderCloses)

            assertEquals(emptyList<String>(), events)
        }

    @Test
    fun aVoiceRecorderThatNeverClosesDoesNotHoldTheHandoffForever() =
        runTest {
            policy().settle(inputs(voiceMode = true, onScreen = false)) { delay(Long.MAX_VALUE) }

            assertEquals("the listener still comes back after the bound", listOf("resume"), events)
        }

    @Test
    fun theOverlayKeepsTheMicWhetherOrNotTheAppIsOnScreen() =
        runTest {
            val policy = policy()
            policy.settle(inputs(voiceMode = true, overlay = true, onScreen = false), voiceRecorderCloses)
            policy.beforeCapture(overlayActive = true)

            val untouched = listOf("pause", "wake recorder closed")
            assertEquals("the overlay already took the mic; nothing resumes or repauses", untouched, events)
        }

    @Test
    fun theComposerStandsDownAsBeforeWithoutAwaitingAnything() =
        runTest {
            policy().settle(inputs(voiceMode = false, listening = false), voiceRecorderCloses)

            assertEquals(listOf("resume"), events)
        }

    @Test
    fun aComposerCaptureOnScreenPausesTheListener() =
        runTest {
            policy().settle(inputs(listening = true), voiceRecorderCloses)

            assertEquals(listOf("pause", "wake recorder closed"), events)
        }

    @Test
    fun leavingTheScreenDuringAComposerCaptureAwaitsItsRecorderBeforeTheListenerResumes() =
        runTest {
            policy().settle(inputs(listening = true, onScreen = false), voiceRecorderCloses)

            assertEquals(listOf("voice recorder closed", "resume"), events)
        }

    @Test
    fun aFastReturnCannotBeOverrunByAnInFlightLeaveSettle() =
        runTest {
            val policy = policy()
            val leave =
                launch {
                    policy.settle(inputs(voiceMode = true, onScreen = false)) {
                        delay(100)
                        events += "voice recorder closed"
                    }
                }
            runCurrent()
            policy.beforeCapture(overlayActive = false)
            leave.join()

            assertEquals(
                listOf("voice recorder closed", "resume", "pause", "wake recorder closed"),
                events,
            )
        }
}
