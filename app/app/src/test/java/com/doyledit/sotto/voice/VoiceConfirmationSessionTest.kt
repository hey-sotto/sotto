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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [VoiceConfirmationSession], the hands-free half of a high-risk confirmation:
 * it speaks the read-back, listens (chiming the moment the mic is hot), and hears a yes or a no.
 * Every way the conversation can go wrong (silence, a second unclear answer, a recognizer or voice
 * failure, the overlay closing mid-question) ends in DENIED, so nothing runs without a clear yes.
 * A surface that may not ask out loud (locked, hidden, muted, or the turn was typed) hands the
 * question back to the card, as null. The TTS, the recognizer, and the earcon are fakes; the 8 s
 * listen window runs on virtual time.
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
            readBack = "Text Mom's mobile: I'm on my way home. Send it, yes or no?",
        )

    /** Records what was said and the order of speech, listens, and chimes. */
    private class Script(
        vararg answers: suspend () -> String?,
        private val sayFails: Boolean = false,
        private val onSay: () -> Unit = {},
    ) {
        val events = mutableListOf<String>()
        private val queue = ArrayDeque(answers.toList())

        val tts =
            ConfirmationSpeech { text ->
                events += "say:$text"
                onSay()
                if (sayFails) error("voice not loaded")
            }
        val earcon = ConfirmationEarcon { events += "chime" }
        val dictation =
            ConfirmationDictation { onMicHot ->
                events += "listen"
                onMicHot()
                val next = queue.removeFirstOrNull() ?: awaitCancellation()
                next()
            }
    }

    /** Interrupt signals (screen off, the phone locking) a test can fire by hand. */
    private class FakeInterrupts : QuestionInterrupts {
        var listener: (() -> Unit)? = null
        var watches = 0

        override fun watch(onInterrupt: () -> Unit): AutoCloseable {
            watches++
            listener = onInterrupt
            return AutoCloseable { listener = null }
        }
    }

    private fun session(
        script: Script,
        mayAsk: (ConfirmationRequest) -> Boolean = { true },
        interrupts: QuestionInterrupts = QuestionInterrupts.None,
    ) = VoiceConfirmationSession(
        script.tts,
        script.dictation,
        script.earcon,
        mayAsk = mayAsk,
        interrupts = interrupts,
    )

    @Test
    fun yesApproves() =
        runTest {
            val script = Script({ "Yes, send it." })

            assertEquals(Decision.APPROVED, session(script).ask(request))
            // The chime plays once the mic is hot, after listening began, never before.
            assertEquals(listOf("say:${request.readBack}", "listen", "chime"), script.events)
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
            assertEquals(listOf("say:${request.readBack}", "listen", "chime"), script.events)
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
                    "listen",
                    "chime",
                    "say:Sorry, say yes to send it, or cancel?",
                    "listen",
                    "chime",
                ),
                script.events,
            )
        }

    @Test
    fun unclearThenYesApproves() =
        runTest {
            val script = Script({ "Hmm, what?" }, { "Yeah." })

            assertEquals(Decision.APPROVED, session(script).ask(request))
            assertEquals("say:Sorry, say yes to send it, or cancel?", script.events[3])
        }

    @Test
    fun theReAskForACallAsksForAYesItCanAccept() =
        runTest {
            val call = request.copy(tool = "place_call", readBack = "Call Mom's mobile, yes or no?")
            val script = Script({ "Hmm?" }, { "Yes." })

            assertEquals(Decision.APPROVED, session(script).ask(call))
            assertEquals("say:Sorry, say yes to call, or cancel?", script.events[3])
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
            // A closed session answers nothing it is asked afterwards, and takes no new questions.
            assertEquals(Decision.DENIED, subject.ask(request))
            assertFalse(subject.canAsk(request))
        }

    @Test
    fun mutingMidQuestionHandsItToTheCard() =
        runTest {
            var listening = true
            val script =
                Script({
                    try {
                        awaitCancellation()
                    } finally {
                        listening = false
                    }
                })
            val subject = session(script)
            val answer = async { subject.ask(request) }
            runCurrent()

            subject.withdraw()

            assertNull("a withdrawn question goes to the card, it is not answered", answer.await())
            assertFalse("the mic must close with the question", listening)
            assertEquals(ConfirmationVoiceState.IDLE, subject.state.value)
            // Withdrawing is not closing: the next question is asked out loud again.
            assertTrue(subject.canAsk(request))
        }

    @Test
    fun aSurfaceThatMayNotAskHandsTheQuestionToTheCard() =
        runTest {
            val script = Script({ "yes" })
            val subject = session(script, mayAsk = { false })

            assertFalse(subject.canAsk(request))
            assertNull(subject.ask(request))
            assertTrue("nothing is spoken on a locked or hidden surface", script.events.isEmpty())
        }

    @Test
    fun aDeviceLockedWhileTheQuestionPlaysHandsItToTheCard() =
        runTest {
            var unlocked = true
            val script = Script({ "yes" }, onSay = { unlocked = false })

            assertNull(session(script, mayAsk = { unlocked }).ask(request))
            assertFalse("a locked phone must not take a spoken yes", "listen" in script.events)
        }

    @Test
    fun aWithdrawBeforeTheQuestionStartsHandsItToTheCard() =
        runTest {
            val script = Script({ "Yes." })
            lateinit var subject: VoiceConfirmationSession
            var first = true
            // The withdraw lands after ask has checked the surface and before the question is
            // published as in flight, where it used to find nothing to cancel.
            subject =
                session(
                    script,
                    mayAsk = {
                        if (first) {
                            first = false
                            subject.withdraw()
                        }
                        true
                    },
                )

            assertNull(subject.ask(request))
            assertTrue("no read-back may play after a withdraw", script.events.isEmpty())
        }

    @Test
    fun aDeviceLockedBeforeTheReAskHandsItToTheCardWithoutSpeaking() =
        runTest {
            // The phone locks during the first listen without the screen going off (there is no
            // broadcast for that), and the answer is unclear. The re-ask must not be said aloud.
            var unlocked = true
            val script =
                Script({
                    unlocked = false
                    "Hmm, what?"
                })

            assertNull(session(script, mayAsk = { unlocked }).ask(request))
            assertEquals(
                "no re-ask is spoken on a locked phone",
                listOf("say:${request.readBack}"),
                script.events.filter { it.startsWith("say:") },
            )
        }

    @Test
    fun aDeviceThatLocksDuringTheListenStillHonorsANo() =
        runTest {
            // Denying needs no unlock, so a spoken no stands even if the phone locked meanwhile.
            var unlocked = true
            val script =
                Script({
                    unlocked = false
                    "No."
                })

            assertEquals(Decision.DENIED, session(script, mayAsk = { unlocked }).ask(request))
        }

    @Test
    fun aRequestQueuedBehindAWithdrawnQuestionGoesToTheCard() =
        runTest {
            val script = Script({ awaitCancellation() }, { "Yes." })
            val subject = session(script)
            val first = async { subject.ask(request) }
            runCurrent()
            // A second request waits behind the first question.
            val second = async { subject.ask(request.copy(invocationId = "call_2")) }
            runCurrent()

            // The owner mutes (or the screen goes off) while both are pending.
            subject.withdraw()

            assertNull(first.await())
            assertNull("the queued request must not be asked after a withdraw", second.await())
            assertEquals("only the first question was ever spoken", 1, script.events.count { it.startsWith("say:") })
        }

    @Test
    fun aWatchThatThrowsHandsTheQuestionToTheCard() =
        runTest {
            val script = Script({ "Yes." })
            val failing = QuestionInterrupts { error("receiver registration refused") }

            val subject = session(script, interrupts = failing)

            assertNull(subject.ask(request))
            assertTrue("nothing is spoken without the interrupt watch", script.events.isEmpty())
            assertEquals(ConfirmationVoiceState.IDLE, subject.state.value)
        }

    @Test
    fun aDeviceThatLocksDuringTheListenGetsTheCardEvenForAYes() =
        runTest {
            var unlocked = true
            val script =
                Script({
                    unlocked = false
                    "Yes."
                })

            assertNull(session(script, mayAsk = { unlocked }).ask(request))
        }

    @Test
    fun aScreenOffDuringTheQuestionHandsItToTheCard() =
        runTest {
            var listening = true
            val script =
                Script({
                    try {
                        awaitCancellation()
                    } finally {
                        listening = false
                    }
                })
            val interrupts = FakeInterrupts()
            val subject = session(script, interrupts = interrupts)
            val answer = async { subject.ask(request) }
            runCurrent()
            assertEquals("the screen is watched only while a question is live", 1, interrupts.watches)

            interrupts.listener!!.invoke()

            assertNull(answer.await())
            assertFalse("the mic must close with the question", listening)
            assertNull("the watch is dropped once the question ends", interrupts.listener)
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
