// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test
import kotlin.coroutines.EmptyCoroutineContext

/**
 * Unit tests for the on-device adapters of [VoiceConfirmationSession.onDevice], over a dictation
 * fake that behaves like [OnDeviceDictation] where it matters: [OnDeviceDictation.cancel] only
 * signals the capture, the recorder closes later ([OnDeviceDictation.awaitReleased]), and a
 * [OnDeviceDictation.start] while a capture is still running does not begin a new one (the
 * running capture keeps going and its final lands). A capture that is live while the read-back
 * plays hears the read-back.
 *
 * The danger these pin down: a mic already hot when a confirmation arrives (hands-free voice mode
 * sitting in Listening) records the phone's own "... Send it?" and hands it back as the answer.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class VoiceConfirmationAdaptersTest {
    private val request =
        ConfirmationRequest(
            invocationId = "call_1",
            turnId = "turn_1",
            tool = "send_sms",
            risk = Risk.HIGH,
            prompt = "Text Mom?",
            // Echo-prone on purpose (the old wording): its tail alone is a complete yes, so a
            // capture that hears it proves the release ordering, not the wording.
            readBack = "Text Mom's mobile: I'm on my way home. Send it?",
        )

    /**
     * A recognizer with one exclusive recorder. [answers] is what a fresh capture hears from the
     * human, one per capture; null is silence.
     */
    private class FakeDictation(
        private val scope: CoroutineScope,
        answers: List<String?>,
        val events: MutableList<String>,
    ) : DictationEngine {
        override val state = MutableStateFlow(DictationState())
        private val answers = ArrayDeque(answers)
        private var recorderOpen = false
        private var signalled = false
        private var heard: String? = null

        /** A capture the voice loop started earlier and never closed. */
        fun captureAlreadyLive() {
            recorderOpen = true
            state.value = DictationState(isListening = true, capturing = true)
        }

        /** Sound reaching the mic: a live, unsignalled capture hears the last sentence. */
        fun soundInTheRoom(text: String) {
            if (recorderOpen && !signalled) heard = text.substringAfterLast(". ")
        }

        override fun start(
            handsFree: Boolean,
            contactBias: Boolean,
        ) {
            events += if (contactBias) "start" else "start unbiased"
            signalled = false
            if (recorderOpen) {
                // OnDeviceDictation.beginCapture returns early while a capture runs, and that
                // capture's final (whatever it heard) is what the caller then reads.
                state.value = DictationState(isListening = false, finalText = heard)
                return
            }
            recorderOpen = true
            state.value = DictationState(isListening = true, capturing = true)
            val answer = answers.removeFirstOrNull()
            if (answer != null) {
                scope.launch {
                    delay(ANSWER_DELAY_MS)
                    state.value = DictationState(isListening = false, finalText = answer)
                }
            }
        }

        override fun cancel() {
            events += "cancel"
            signalled = true
            state.value = DictationState()
        }

        override suspend fun awaitReleased() {
            events += "released"
            recorderOpen = false
            heard = null
        }
    }

    private fun session(
        dictation: FakeDictation,
        events: MutableList<String>,
    ) = VoiceConfirmationSession.onDevice(
        tts =
            SpeechEngine { text, _, _ ->
                events += "say"
                dictation.soundInTheRoom(text)
            },
        dictation = dictation,
        speakerId = { 0 },
        speed = { 1f },
        earcon = ConfirmationEarcon { events += "chime" },
        mayAsk = { true },
        engineContext = EmptyCoroutineContext,
        micGuard = { events += "guard" },
    )

    @Test
    fun aCaptureAlreadyLiveCannotAnswerTheReadBack() =
        runTest {
            val events = mutableListOf<String>()
            val dictation = FakeDictation(backgroundScope, answers = listOf(null), events = events)
            dictation.captureAlreadyLive()

            // The human says nothing. Only the phone's own "Send it?" was ever in the room.
            assertEquals(Decision.DENIED, session(dictation, events).ask(request))
        }

    @Test
    fun theLiveCaptureIsClosedBeforeTheQuestionIsSpoken() =
        runTest {
            val events = mutableListOf<String>()
            val dictation = FakeDictation(backgroundScope, answers = listOf("Yes."), events = events)
            dictation.captureAlreadyLive()

            assertEquals(Decision.APPROVED, session(dictation, events).ask(request))
            assertEquals(
                listOf(
                    // Cancel and wait for the recorder before speaking, so it cannot hear the question.
                    "cancel",
                    "released",
                    "say",
                    // A beat after the question drains, so its tail cannot reach the mic.
                    "guard",
                    // And again before listening, so a fresh capture always starts.
                    "cancel",
                    "released",
                    // A yes or no needs no contact names, so the capture skips the contact book.
                    "start unbiased",
                    // The chime once the mic is hot, then the mic closed after the answer.
                    "chime",
                    "cancel",
                ),
                events,
            )
        }

    @Test
    fun theMicOpensOnlyAfterTheDefaultGuardFollowingTheQuestion() =
        runTest {
            val events = mutableListOf<String>()
            val dictation = FakeDictation(backgroundScope, answers = listOf("Yes."), events = events)
            var spokeAt = -1L
            var startedAt = -1L
            val timed =
                object : DictationEngine by dictation {
                    override fun start(
                        handsFree: Boolean,
                        contactBias: Boolean,
                    ) {
                        startedAt = testScheduler.currentTime
                        dictation.start(handsFree, contactBias)
                    }
                }
            val subject =
                VoiceConfirmationSession.onDevice(
                    tts = SpeechEngine { _, _, _ -> spokeAt = testScheduler.currentTime },
                    dictation = timed,
                    speakerId = { 0 },
                    speed = { 1f },
                    earcon = ConfirmationEarcon { },
                    mayAsk = { true },
                    engineContext = EmptyCoroutineContext,
                )

            assertEquals(Decision.APPROVED, subject.ask(request))
            assertEquals(VoiceConfirmationSession.MIC_GUARD_MS, startedAt - spokeAt)
            assertEquals(300L, VoiceConfirmationSession.MIC_GUARD_MS)
        }

    @Test
    fun aListenThatTimesOutStillClosesTheMic() =
        runTest {
            val events = mutableListOf<String>()
            val dictation = FakeDictation(backgroundScope, answers = listOf(null), events = events)

            assertEquals(Decision.DENIED, session(dictation, events).ask(request))
            assertEquals("cancel", events.last())
            assertEquals(DictationState(), dictation.state.value)
        }

    @Test
    fun aRecognizerErrorClosesTheMicAndDenies() =
        runTest {
            val events = mutableListOf<String>()
            val dictation = FakeDictation(backgroundScope, answers = emptyList(), events = events)
            val failing =
                object : DictationEngine by dictation {
                    override fun start(
                        handsFree: Boolean,
                        contactBias: Boolean,
                    ) {
                        dictation.start(handsFree, contactBias)
                        dictation.state.value = DictationState(error = "Microphone permission needed")
                    }
                }
            val subject =
                VoiceConfirmationSession.onDevice(
                    tts = SpeechEngine { _, _, _ -> },
                    dictation = failing,
                    speakerId = { 0 },
                    speed = { 1f },
                    earcon = ConfirmationEarcon { },
                    mayAsk = { true },
                    engineContext = EmptyCoroutineContext,
                )

            assertEquals(Decision.DENIED, subject.ask(request))
            assertEquals("cancel", events.last())
        }

    private companion object {
        const val ANSWER_DELAY_MS = 500L
    }
}
