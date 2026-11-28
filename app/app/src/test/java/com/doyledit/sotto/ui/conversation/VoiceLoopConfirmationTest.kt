// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.ToolConfirmationController
import com.doyledit.sotto.tools.ToolConfirmationIntent
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.voice.ConfirmationDictation
import com.doyledit.sotto.voice.ConfirmationEarcon
import com.doyledit.sotto.voice.ConfirmationSpeech
import com.doyledit.sotto.voice.VoiceConfirmationSession
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * A configuration change (rotation, dark mode, font scale, locale) disposes the in-app voice
 * surface while a spoken question is live (issue #441). The surface withdraws the question to the
 * card instead of denying it; a real exit still denies. The session, the controller and its pending
 * entry are the real ones, with a fake voice and a recognizer the test releases by hand.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class VoiceLoopConfirmationTest {
    private val request =
        ConfirmationRequest(
            invocationId = "call_1",
            turnId = "turn_1",
            tool = "send_sms",
            risk = Risk.HIGH,
            prompt = "Text Mom?",
            readBack = "Text Mom's mobile: on my way. Send it, yes or no?",
        )

    /** A recognizer that hears nothing until the test hands it an answer. */
    private class HeldAnswer {
        val answer = CompletableDeferred<String?>()
        val dictation =
            ConfirmationDictation { onMicHot ->
                onMicHot()
                answer.await()
            }
    }

    private fun session(held: HeldAnswer) =
        VoiceConfirmationSession(
            ConfirmationSpeech { },
            held.dictation,
            ConfirmationEarcon { },
        )

    @Test
    fun aConfigurationChangeWithdrawsAndNeverDenies() =
        runTest {
            val held = HeldAnswer()
            val subject = session(held)
            val question = async { subject.ask(request) }
            runCurrent()

            subject.endSurface(changingConfigurations = true)

            assertNull("handed to the card, not denied", question.await())
        }

    @Test
    fun aRealExitStillDenies() =
        runTest {
            val held = HeldAnswer()
            val subject = session(held)
            val question = async { subject.ask(request) }
            runCurrent()

            subject.endSurface(changingConfigurations = false)

            assertEquals(Decision.DENIED, question.await())
        }

    @Test
    fun aWithdrawnQuestionStaysPendingAndTheCardApprovesItOnce() =
        runTest {
            val held = HeldAnswer()
            val subject = session(held)
            val controller = ToolConfirmationController()
            controller.registerVoice(subject)
            val decision = async { controller.confirm(request) }
            runCurrent()

            controller.unregisterVoice(subject)
            subject.endSurface(changingConfigurations = true)
            runCurrent()

            assertEquals("the card now holds the request", "call_1", controller.state.value.pending?.invocationId)
            assertEquals(false, decision.isCompleted)
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            assertEquals("the first tap wins, once", Decision.APPROVED, decision.await())
            assertNull(controller.state.value.pending)
        }

    @Test
    fun aWithdrawnQuestionTheCardDeniesResolvesDeniedOnce() =
        runTest {
            val held = HeldAnswer()
            val subject = session(held)
            val controller = ToolConfirmationController()
            controller.registerVoice(subject)
            val decision = async { controller.confirm(request) }
            runCurrent()

            controller.unregisterVoice(subject)
            subject.endSurface(changingConfigurations = true)
            runCurrent()
            assertEquals("the card holds it", "call_1", controller.state.value.pending?.invocationId)
            assertEquals("not denied by the teardown", false, decision.isCompleted)
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))

            assertEquals(Decision.DENIED, decision.await())
        }

    @Test
    fun aYesHeardDuringTheTeardownNeverApproves() =
        runTest {
            val held = HeldAnswer()
            val subject = session(held)
            val controller = ToolConfirmationController()
            controller.registerVoice(subject)
            val decision = async { controller.confirm(request) }
            runCurrent()

            controller.unregisterVoice(subject)
            subject.endSurface(changingConfigurations = true)
            held.answer.complete("yes, send it")
            runCurrent()

            assertEquals("a late yes is ignored; only the card can approve", false, decision.isCompleted)
            assertNotNull(controller.state.value.pending)
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            assertEquals(Decision.DENIED, decision.await())
        }

    @Test
    fun anAmbiguousAnswerAfterAWithdrawIsIgnoredToo() =
        runTest {
            val held = HeldAnswer()
            val subject = session(held)
            val question = async { subject.ask(request) }
            runCurrent()

            subject.endSurface(changingConfigurations = true)
            held.answer.complete("hmm, maybe")

            assertNull(question.await())
        }
}
