// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.notify.AlertCenter
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.RecordingNotifier
import com.doyledit.sotto.notify.SottoAlert
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ToolConfirmationController], the MVI bridge from the handler's suspended
 * `confirm` to the on-screen card (docs/specs/tools.md section 3.4). They assert the card is
 * published while a decision is pending, that Approve and Deny resolve the suspended call,
 * that a cancelled confirmation dismisses the card, and that concurrent confirmations queue
 * behind a single visible head.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ToolConfirmationControllerTest {
    private fun request(
        invocationId: String,
        tool: String = "send_sms",
    ) = ConfirmationRequest(
        invocationId = invocationId,
        turnId = "turn_1",
        tool = tool,
        risk = Risk.HIGH,
        prompt = "Run $tool?",
    )

    @Test
    fun approveResolvesTheSuspendedConfirmation() =
        runTest {
            val controller = ToolConfirmationController()
            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))

            assertEquals(Decision.APPROVED, pending.await())
            assertNull(controller.state.value.pending)
        }

    @Test
    fun denyResolvesWithDenied() =
        runTest {
            val controller = ToolConfirmationController()
            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            assertEquals(Decision.DENIED, pending.await())
        }

    @Test
    fun emitsADecidedEffect() =
        runTest {
            val controller = ToolConfirmationController()
            val effects = mutableListOf<ToolConfirmationEffect>()
            val collector = launch { controller.effects.collect { effects.add(it) } }

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            pending.await()
            runCurrent()

            assertEquals(ToolConfirmationEffect.Decided("call_1", Decision.APPROVED), effects.single())
            collector.cancel()
        }

    @Test
    fun cancellingConfirmationDismissesTheCard() =
        runTest {
            val controller = ToolConfirmationController()
            val pending = launch { controller.confirm(request("call_1")) }
            runCurrent()
            assertEquals("call_1", controller.state.value.pending?.invocationId)

            pending.cancel()
            runCurrent()
            assertNull(controller.state.value.pending)
        }

    @Test
    fun aPendingConfirmationAlertsTheUser() =
        runTest {
            // The card is invisible while the app is backgrounded, and the phone's 120 s budget
            // is already running, so a waiting confirmation has to reach the tray (#301).
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals(SottoAlert.ActionNeeded("send_sms", "Run send_sms?"), notifier.posted.single())

            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            pending.await()

            assertEquals(listOf(AlertSlot.ACTION_NEEDED), notifier.cleared)
        }

    @Test
    fun aCancelledConfirmationClearsItsAlert() =
        runTest {
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            val pending = launch { controller.confirm(request("call_1")) }
            runCurrent()

            pending.cancel()
            runCurrent()

            assertEquals(listOf(AlertSlot.ACTION_NEEDED), notifier.cleared)
        }

    @Test
    fun theQueuedConfirmationBecomesTheAlertWhenTheHeadIsDecided() =
        runTest {
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            val first = async { controller.confirm(request("call_1")) }
            val second = async { controller.confirm(request("call_2", tool = "place_call")) }
            runCurrent()

            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            first.await()
            runCurrent()

            assertEquals(SottoAlert.ActionNeeded("place_call", "Run place_call?"), notifier.posted.last())
            controller.onIntent(ToolConfirmationIntent.Deny("call_2"))
            second.await()
        }

    @Test
    fun concurrentConfirmationsQueueBehindTheHead() =
        runTest {
            val controller = ToolConfirmationController()
            val first = async { controller.confirm(request("call_1")) }
            val second = async { controller.confirm(request("call_2", tool = "place_call")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            runCurrent()

            assertEquals("call_2", controller.state.value.pending?.invocationId)
            controller.onIntent(ToolConfirmationIntent.Deny("call_2"))
            first.await()
            second.await()
            assertNull(controller.state.value.pending)
        }

    @Test
    fun cardUsedWhenNoVoiceSession() =
        runTest {
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            val voice = VoiceConfirmer { error("an unregistered voice session must not be asked") }
            controller.registerVoice(voice)
            controller.unregisterVoice(voice)

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            assertEquals(SottoAlert.ActionNeeded("send_sms", "Run send_sms?"), notifier.posted.single())
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            assertEquals(Decision.APPROVED, pending.await())
        }

    @Test
    fun anActiveVoiceSessionAnswersInsteadOfTheCard() =
        runTest {
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            val asked = mutableListOf<String>()
            controller.registerVoice(
                VoiceConfirmer { request ->
                    asked += request.invocationId
                    Decision.APPROVED
                },
            )

            assertEquals(Decision.APPROVED, controller.confirm(request("call_1")))
            assertEquals(listOf("call_1"), asked)
            // Spoken, so no card and no tray alert asking for a tap.
            assertNull(controller.state.value.pending)
            assertTrue(notifier.posted.isEmpty())
        }

    @Test
    fun unregisteringAnotherSessionKeepsTheActiveOne() =
        runTest {
            val controller = ToolConfirmationController()
            val active = VoiceConfirmer { Decision.DENIED }
            controller.registerVoice(active)
            controller.unregisterVoice(VoiceConfirmer { Decision.APPROVED })

            assertEquals(Decision.DENIED, controller.confirm(request("call_1")))
        }

    /** A voice surface that may not ask out loud right now (typed turn, hidden, locked, muted). */
    private val cannotAsk =
        object : VoiceConfirmer {
            override fun canAsk(request: ConfirmationRequest): Boolean = false

            override suspend fun ask(request: ConfirmationRequest): Decision? = error("must not be asked")
        }

    @Test
    fun typedTurnGoesToTheCard() =
        runTest {
            val controller = ToolConfirmationController()
            controller.registerVoice(cannotAsk)

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            assertEquals(Decision.DENIED, pending.await())
        }

    @Test
    fun backgroundedSurfaceRaisesTheAlert() =
        runTest {
            // An app in the background gets the tray notification, which needs an unlock to act on.
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            controller.registerVoice(cannotAsk)

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals(SottoAlert.ActionNeeded("send_sms", "Run send_sms?"), notifier.posted.single())
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            pending.await()
            assertEquals(listOf(AlertSlot.ACTION_NEEDED), notifier.cleared)
        }

    @Test
    fun aQuestionHandedBackGoesToTheCardAndAlerts() =
        runTest {
            // Muted, hidden, or locked mid-question: the session gives the question back.
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            controller.registerVoice(VoiceConfirmer { null })

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            assertEquals(SottoAlert.ActionNeeded("send_sms", "Run send_sms?"), notifier.posted.single())
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            assertEquals(Decision.APPROVED, pending.await())
            assertNull(controller.state.value.pending)
            assertEquals(listOf(AlertSlot.ACTION_NEEDED), notifier.cleared)
        }

    @Test
    fun firstDecisionWins() =
        runTest {
            val controller = ToolConfirmationController()
            val effects = mutableListOf<ToolConfirmationEffect>()
            val collector = launch { controller.effects.collect { effects.add(it) } }
            val spoken = CompletableDeferred<Decision>()
            controller.registerVoice(VoiceConfirmer { spoken.await() })

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()
            // A tap (from the notification, say) lands before the spoken answer, then a second
            // tap and the spoken yes arrive late: only the first decision counts.
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            controller.onIntent(ToolConfirmationIntent.Approve("call_1"))
            spoken.complete(Decision.APPROVED)

            assertEquals(Decision.DENIED, pending.await())
            runCurrent()
            assertEquals(listOf(ToolConfirmationEffect.Decided("call_1", Decision.DENIED)), effects)
            collector.cancel()
        }

    @Test
    fun aVoiceSessionThatFailsDenies() =
        runTest {
            val controller = ToolConfirmationController()
            controller.registerVoice(VoiceConfirmer { error("recognizer crashed") })

            assertEquals(Decision.DENIED, controller.confirm(request("call_1")))
        }

    @Test
    fun cancellingASpokenConfirmationStopsTheQuestion() =
        runTest {
            val controller = ToolConfirmationController()
            var stopped = false
            controller.registerVoice(
                VoiceConfirmer {
                    try {
                        awaitCancellation()
                    } finally {
                        stopped = true
                    }
                },
            )
            val pending = launch { controller.confirm(request("call_1")) }
            runCurrent()

            pending.cancel()
            runCurrent()

            assertTrue("the 120 s budget or a barge-in must silence the question", stopped)
        }

    @Test
    fun theRequestCarriesTheReadBackAndArguments() {
        val withDefaults = request("call_1")
        assertEquals("a request with no read-back speaks its prompt", "Run send_sms?", withDefaults.readBack)
        assertEquals(emptyMap<String, String>(), withDefaults.arguments)
    }
}
