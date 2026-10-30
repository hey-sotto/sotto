// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [VoiceConfirmationSession], the hands-free half of a high-risk confirmation:
 * it speaks the read-back, plays the listening earcon, and listens for a yes or a no. Every way
 * the conversation can go wrong (silence, a second unclear answer, a recognizer or voice failure,
 * the overlay closing mid-question) ends in DENIED, so nothing runs without a clear yes. The TTS,
 * the recognizer, and the earcon are fakes; the 8 s listen window runs on virtual time.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class VoiceConfirmationSessionTest {
    private val request =
        ConfirmationRequest(
            invocationId = "call_1",
            turnId = "turn_1",
            tool = "send_sms",
            risk = Risk.HIGH,
            prompt = "Text Mom?",
            recipient = "Mom (mobile) +14155550123",
            arguments = mapOf("to" to "+14155550123", "body" to "I'm on my way home"),
            readBack = "Text Mom's mobile: I'm on my way home. Send it?",
        )

    /** Records what was said and the order of speech, chimes, and listens. */
    private class Script(
        vararg answers: suspend () -> String?,
        private val sayFails: Boolean = false,
    ) {
        val events = mutableListOf<String>()
        private val queue = ArrayDeque(answers.toList())

        val tts =
            ConfirmationSpeech { text ->
                events += "say:$text"
                if (sayFails) error("voice not loaded")
            }
        val earcon = ConfirmationEarcon { events += "chime" }
        val dictation =
            ConfirmationDictation {
                events += "listen"
                val next = queue.removeFirstOrNull() ?: awaitCancellation()
                next()
            }
    }

    private fun session(script: Script) = VoiceConfirmationSession(script.tts, script.dictation, script.earcon)

    @Test
    fun yesApproves() =
        runTest {
            val script = Script({ "Yes, send it." })

            assertEquals(Decision.APPROVED, session(script).ask(request))
            assertEquals(listOf("say:${request.readBack}", "chime", "listen"), script.events)
        }

    @Test
    fun noDenies() =
        runTest {
            val script = Script({ "No." })

            assertEquals(Decision.DENIED, session(script).ask(request))
        }

    @Test
    fun silenceDenies() =
        runTest {
            val script = Script({ awaitCancellation() })

            assertEquals(Decision.DENIED, session(script).ask(request))
            // One listen, given up after the 8 s window, with no second ask.
            assertEquals(VoiceConfirmationSession.LISTEN_TIMEOUT_MS, currentTime)
            assertEquals(listOf("say:${request.readBack}", "chime", "listen"), script.events)
        }

    @Test
    fun aRecognizerThatEndsWithNothingDenies() =
        runTest {
            val script = Script({ null })

            assertEquals(Decision.DENIED, session(script).ask(request))
        }

    @Test
    fun unclearTwiceDenies() =
        runTest {
            val script = Script({ "Hmm, what?" }, { "Pardon?" })

            assertEquals(Decision.DENIED, session(script).ask(request))
            assertEquals(
                listOf(
                    "say:${request.readBack}",
                    "chime",
                    "listen",
                    "say:${VoiceConfirmationSession.REASK}",
                    "chime",
                    "listen",
                ),
                script.events,
            )
        }

    @Test
    fun unclearThenYesApproves() =
        runTest {
            val script = Script({ "Hmm, what?" }, { "Yeah." })

            assertEquals(Decision.APPROVED, session(script).ask(request))
            assertEquals("say:Sorry, send it or cancel?", script.events[3])
        }

    @Test
    fun recognizerErrorDenies() =
        runTest {
            val script = Script({ throw IllegalStateException("Microphone permission needed") })

            assertEquals(Decision.DENIED, session(script).ask(request))
        }

    @Test
    fun ttsErrorDenies() =
        runTest {
            val script = Script({ "yes" }, sayFails = true)

            assertEquals(Decision.DENIED, session(script).ask(request))
            assertFalse("a read-back nobody heard must not open the mic", "listen" in script.events)
        }

    @Test
    fun overlayClosedMidQuestionDenies() =
        runTest {
            val script = Script({ awaitCancellation() })
            val subject = session(script)
            val answer = async { subject.ask(request) }
            runCurrent()
            assertEquals(ConfirmationVoiceState.LISTENING, subject.state.value)

            subject.close()

            assertEquals(Decision.DENIED, answer.await())
            assertEquals(ConfirmationVoiceState.IDLE, subject.state.value)
            // A closed session answers nothing it is asked afterwards.
            assertEquals(Decision.DENIED, subject.ask(request))
        }

    @Test
    fun theStateFollowsTheConversation() =
        runTest {
            val heard = CompletableDeferred<String?>()
            val script = Script({ heard.await() })
            val subject = session(script)
            assertEquals(ConfirmationVoiceState.IDLE, subject.state.value)

            val answer = async { subject.ask(request) }
            runCurrent()
            assertEquals(ConfirmationVoiceState.LISTENING, subject.state.value)
            advanceTimeBy(1_000)
            heard.complete("sure")

            assertEquals(Decision.APPROVED, answer.await())
            assertEquals(ConfirmationVoiceState.IDLE, subject.state.value)
            assertTrue(currentTime < VoiceConfirmationSession.LISTEN_TIMEOUT_MS)
        }
}
