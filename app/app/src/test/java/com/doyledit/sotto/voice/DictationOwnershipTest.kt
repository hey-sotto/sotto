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
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.coroutines.EmptyCoroutineContext

/**
 * One voice surface owns the shared dictation engine at a time (issue #440): the in-app voice mode
 * and the wake overlay both run a loop over the one engine, and only the most recently shown
 * surface may hear it.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class DictationOwnershipTest {
    /** The shared engine: one capture, whose final the next reader sees whoever asked for it. */
    private class SharedEngine(
        private val scope: CoroutineScope,
        private val answer: String? = null,
    ) : DictationEngine {
        override val state = MutableStateFlow(DictationState())
        var starts = 0
        var cancels = 0

        override fun start(
            handsFree: Boolean,
            contactBias: Boolean,
        ) {
            starts++
            state.value = DictationState(isListening = true, capturing = true)
            if (answer != null) {
                scope.launch {
                    delay(ANSWER_DELAY_MS)
                    state.value = DictationState(isListening = false, finalText = answer)
                }
            }
        }

        override fun cancel() {
            cancels++
            state.value = DictationState()
        }

        override suspend fun awaitReleased() = Unit
    }

    private val request =
        ConfirmationRequest(
            invocationId = "call_1",
            turnId = "turn_1",
            tool = "send_sms",
            risk = Risk.HIGH,
            prompt = "Text Mom?",
            readBack = "Text Mom's mobile: on my way. Do you want me to send it? Say yes or no.",
        )

    private class Surfaces(
        val engine: SharedEngine,
        val ownership: DictationOwnership,
        scope: CoroutineScope,
    ) {
        val inApp = Any()
        val overlay = Any()
        val inAppView = OwnedDictation(engine, ownership, inApp, scope)
        val overlayView = OwnedDictation(engine, ownership, overlay, scope)
    }

    private fun surfaces(
        scope: CoroutineScope,
        answer: String? = null,
    ): Surfaces {
        val engine = SharedEngine(scope, answer)
        return Surfaces(engine, DictationOwnership(engine), scope)
    }

    @Test
    fun aRecreatedSurfaceDoesNotTakeTheEngineFromAShownOverlay() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)
            // Rotation: the old in-app surface leaves, a new one joins without taking the top.
            val recreated = Any()
            s.ownership.hide(s.inApp)
            val cancelsBefore = s.engine.cancels

            s.ownership.show(recreated, onTop = false)

            assertTrue("the overlay keeps the engine", s.ownership.owns(s.overlay))
            assertEquals("and its capture is not cancelled", cancelsBefore, s.engine.cancels)
            s.ownership.hide(s.overlay)
            assertTrue("the recreated surface is next in line", s.ownership.owns(recreated))
        }

    @Test
    fun aRecreatedSurfaceOwnsTheEngineWhenNothingElseIsShown() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            val recreated = Any()

            s.ownership.show(recreated, onTop = false)

            assertTrue(s.ownership.owns(recreated))
        }

    @Test
    fun aRecreatedSurfaceAlreadyInTheStackKeepsItsPlace() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)

            s.ownership.show(s.inApp, onTop = false)

            assertTrue(s.ownership.owns(s.overlay))
        }

    @Test
    fun aSurfaceThatDoesNotOwnTheEngineNeverSeesTheOverlaysSpokenAnswer() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope, answer = "Yes.")
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)
            // The in-app loop turns every final it sees into a chat turn.
            val chatTurns = mutableListOf<String>()
            scope.launch { s.inAppView.state.collect { state -> state.finalText?.let(chatTurns::add) } }

            val session =
                VoiceConfirmationSession.onDevice(
                    tts = SpeechEngine { _, _, _ -> },
                    dictation = s.overlayView,
                    speakerId = { 0 },
                    speed = { 1f },
                    earcon = ConfirmationEarcon { },
                    engineContext = EmptyCoroutineContext,
                    micGuard = { },
                )

            assertEquals(Decision.APPROVED, session.ask(request))
            assertEquals("the in-app loop must not turn the answer into a chat turn", emptyList<String>(), chatTurns)
        }

    @Test
    fun aSurfaceThatDoesNotOwnTheEngineNeverOpensItsMic() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)
            s.engine.starts = 0
            s.engine.cancels = 0

            s.inAppView.start(handsFree = true)
            s.inAppView.stop()
            s.inAppView.cancel()

            assertEquals(0, s.engine.starts)
            assertEquals("a covered surface must not cancel the owner's capture", 0, s.engine.cancels)
        }

    @Test
    fun theOwnerAloneIsHeard() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope, answer = "hello")
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)

            s.overlayView.start(handsFree = true)
            delay(ANSWER_DELAY_MS + 1)

            assertEquals("hello", s.overlayView.state.value.finalText)
            assertNull(s.inAppView.state.value.finalText)
            assertFalse(s.inAppView.state.value.isListening)
        }

    @Test
    fun hidingTheTopSurfaceReturnsOwnershipToTheOneShownBeforeIt() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            s.ownership.show(s.inApp)
            assertTrue(s.ownership.owns(s.inApp))
            s.ownership.show(s.overlay)
            assertTrue(s.ownership.owns(s.overlay))
            assertFalse(s.ownership.owns(s.inApp))

            s.ownership.hide(s.overlay)

            assertTrue(s.ownership.owns(s.inApp))
            assertTrue(s.inAppView.owning.value)
            assertFalse(s.overlayView.owning.value)
        }

    @Test
    fun hidingACoveredSurfaceKeepsTheOwner() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)

            s.ownership.hide(s.inApp)

            assertTrue(s.ownership.owns(s.overlay))
        }

    @Test
    fun showingASurfaceAgainMovesItToTheTop() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope)
            s.ownership.show(s.inApp)
            s.ownership.show(s.overlay)
            s.ownership.show(s.inApp)

            assertTrue(s.ownership.owns(s.inApp))
            s.ownership.hide(s.inApp)
            assertTrue("the overlay is next in the stack", s.ownership.owns(s.overlay))
        }

    @Test
    fun aChangeOfOwnerClosesTheOldOwnersCaptureAndClearsItsFinal() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope, answer = "left over")
            s.ownership.show(s.inApp)
            s.inAppView.start(handsFree = true)
            delay(ANSWER_DELAY_MS + 1)
            assertEquals("left over", s.inAppView.state.value.finalText)

            s.ownership.show(s.overlay)
            s.ownership.hide(s.overlay)

            val finalText = s.inAppView.state.value.finalText
            assertNull("a final the old owner never consumed must not reach the next owner", finalText)
        }

    @Test
    fun aLoneInAppSurfaceIsHeardAsBefore() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope, answer = "set a timer")
            s.ownership.show(s.inApp)

            s.inAppView.start(handsFree = true)
            delay(ANSWER_DELAY_MS + 1)

            assertEquals("set a timer", s.inAppView.state.value.finalText)
            s.inAppView.cancel()
            assertNull(s.inAppView.state.value.finalText)
        }

    @Test
    fun aLoneOverlayIsHeardAsBefore() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val s = surfaces(scope, answer = "what time is it")
            s.ownership.show(s.overlay)

            s.overlayView.start(handsFree = true)
            delay(ANSWER_DELAY_MS + 1)

            assertEquals("what time is it", s.overlayView.state.value.finalText)
        }

    /** A session over one surface's view, as the app builds it. */
    private fun sessionOver(dictation: DictationEngine) =
        VoiceConfirmationSession.onDevice(
            tts = SpeechEngine { _, _, _ -> },
            dictation = dictation,
            speakerId = { 0 },
            speed = { 1f },
            earcon = ConfirmationEarcon { },
            engineContext = EmptyCoroutineContext,
            micGuard = { },
        )

    /**
     * The app mirrors a surface's state on the composition's dispatching scope, not an unconfined
     * one. A mirror that trails the engine by a dispatch let `listenOnce` read the pre-start state
     * (not listening) right after `start`, and settle as silence: every spoken confirmation denied.
     */
    private fun TestScope.dispatchingScope() = CoroutineScope(StandardTestDispatcher(testScheduler))

    @Test
    fun aLoneOverlaysSpokenYesIsHeardOnADispatchingScope() =
        runTest {
            val engine = SharedEngine(backgroundScope, answer = "Yes.")
            val ownership = DictationOwnership(engine)
            val overlay = Any()
            val view = OwnedDictation(engine, ownership, overlay, dispatchingScope())
            ownership.show(overlay)

            assertEquals(Decision.APPROVED, sessionOver(view).ask(request))
        }

    @Test
    fun aLoneInAppSurfacesSpokenYesIsHeardOnADispatchingScope() =
        runTest {
            val engine = SharedEngine(backgroundScope, answer = "Yes.")
            val ownership = DictationOwnership(engine)
            val inApp = Any()
            val view = OwnedDictation(engine, ownership, inApp, dispatchingScope())
            ownership.show(inApp)

            assertEquals(Decision.APPROVED, sessionOver(view).ask(request))
        }

    @Test
    fun aCoveredComposerNeitherHearsNorCancelsTheOverlay() =
        runTest {
            val scope = CoroutineScope(UnconfinedTestDispatcher(testScheduler))
            val engine = SharedEngine(scope, answer = "open the pod bay doors")
            val ownership = DictationOwnership(engine)
            val composer = Any()
            val overlay = Any()
            val composerView = OwnedDictation(engine, ownership, composer, scope)
            val overlayView = OwnedDictation(engine, ownership, overlay, scope)
            ownership.show(composer)
            ownership.show(overlay)
            val drafted = mutableListOf<String>()
            scope.launch { composerView.state.collect { it.finalText?.let(drafted::add) } }

            overlayView.start(handsFree = true)
            composerView.cancel()
            delay(ANSWER_DELAY_MS + 1)

            assertEquals(emptyList<String>(), drafted)
            assertEquals("open the pod bay doors", overlayView.state.value.finalText)
        }

    private companion object {
        const val ANSWER_DELAY_MS = 500L
    }
}
