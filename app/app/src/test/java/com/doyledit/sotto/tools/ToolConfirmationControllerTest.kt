// SPDX-License-Identifier: AGPL-3.0-only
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
            val voice = speaking { error("an unregistered voice session must not be asked") }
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
                speaking { request ->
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
            val active = speaking { Decision.DENIED }
            controller.registerVoice(active)
            controller.unregisterVoice(speaking { Decision.APPROVED })

            assertEquals(Decision.DENIED, controller.confirm(request("call_1")))
        }

    /** A voice surface that may ask every request out loud and answers with [answer]. */
    private fun speaking(answer: suspend (ConfirmationRequest) -> Decision?): VoiceConfirmer =
        object : VoiceConfirmer {
            override fun canAsk(request: ConfirmationRequest): Boolean = true

            override suspend fun ask(request: ConfirmationRequest): Decision? = answer(request)
        }

    @Test
    fun aSurfaceThatDoesNotSayItMayAskGoesToTheCard() =
        runTest {
            // canAsk defaults to false, so an implementation that forgets to override it fails
            // safe to the card instead of skipping the visible, unmuted, unlocked, own-turn gate.
            val notifier = RecordingNotifier()
            val controller = ToolConfirmationController(AlertCenter(notifier))
            controller.registerVoice(VoiceConfirmer { error("a surface that never said it may ask must not be asked") })

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            assertEquals(SottoAlert.ActionNeeded("send_sms", "Run send_sms?"), notifier.posted.single())
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            assertEquals(Decision.DENIED, pending.await())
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
            controller.registerVoice(speaking { null })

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
    fun aQuestionBeingAskedAloudIsPublishedAsAskingNotAsTheCard() =
        runTest {
            val controller = ToolConfirmationController()
            val spoken = CompletableDeferred<Decision>()
            controller.registerVoice(speaking { spoken.await() })

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            // The in-app card stays hidden while the owner is asked out loud; the wake popup
            // reads `asking` to draw its own card with Send and Cancel beside the question.
            assertNull(controller.state.value.pending)
            assertEquals("call_1", controller.state.value.asking?.invocationId)

            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            assertEquals(Decision.DENIED, pending.await())
            assertNull(controller.state.value.asking)
        }

    @Test
    fun aQuestionHandedBackMovesFromAskingToThePendingCard() =
        runTest {
            val controller = ToolConfirmationController()
            controller.registerVoice(speaking { null })

            val pending = async { controller.confirm(request("call_1")) }
            runCurrent()

            assertEquals("call_1", controller.state.value.pending?.invocationId)
            assertNull(controller.state.value.asking)
            controller.onIntent(ToolConfirmationIntent.Deny("call_1"))
            pending.await()
        }

    @Test
    fun firstDecisionWins() =
        runTest {
            val controller = ToolConfirmationController()
            val effects = mutableListOf<ToolConfirmationEffect>()
            val collector = launch { controller.effects.collect { effects.add(it) } }
            val spoken = CompletableDeferred<Decision>()
            controller.registerVoice(speaking { spoken.await() })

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
            controller.registerVoice(speaking { error("recognizer crashed") })

            assertEquals(Decision.DENIED, controller.confirm(request("call_1")))
        }

    @Test
    fun cancellingASpokenConfirmationStopsTheQuestion() =
        runTest {
            val controller = ToolConfirmationController()
            var stopped = false
            controller.registerVoice(
                speaking {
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

    /** A voice surface that speaks only the requests of the turn it sent. */
    private class OwnTurnOnly(
        private val turnId: String,
        val asked: MutableList<String>,
    ) : VoiceConfirmer {
        override fun canAsk(request: ConfirmationRequest): Boolean = request.turnId == turnId

        override suspend fun ask(request: ConfirmationRequest): Decision? {
            asked += "$turnId:${request.invocationId}"
            return Decision.APPROVED
        }
    }

    @Test
    fun twoOverlappingSurfacesEachSpeakOnlyTheirOwnTurnsRequest() =
        runTest {
            // In-app voice mode and the wake overlay can both be open with a spoken turn each.
            val controller = ToolConfirmationController()
            val asked = mutableListOf<String>()
            val inApp = OwnTurnOnly("turn-in-app", asked)
            val overlay = OwnTurnOnly("turn-overlay", asked)
            controller.registerVoice(inApp)
            controller.registerVoice(overlay)

            assertEquals(Decision.APPROVED, controller.confirm(request("call_1").copy(turnId = "turn-in-app")))
            assertEquals(Decision.APPROVED, controller.confirm(request("call_2").copy(turnId = "turn-overlay")))
            assertEquals(listOf("turn-in-app:call_1", "turn-overlay:call_2"), asked)

            // A turn neither surface sent goes to the card.
            val typed = async { controller.confirm(request("call_3").copy(turnId = "turn-typed")) }
            runCurrent()
            assertEquals("call_3", controller.state.value.pending?.invocationId)
            controller.onIntent(ToolConfirmationIntent.Deny("call_3"))
            assertEquals(Decision.DENIED, typed.await())

            // Closing one surface leaves the other speaking its own turn.
            controller.unregisterVoice(overlay)
            assertEquals(Decision.APPROVED, controller.confirm(request("call_4").copy(turnId = "turn-in-app")))
            assertEquals("turn-in-app:call_4", asked.last())
        }
}
