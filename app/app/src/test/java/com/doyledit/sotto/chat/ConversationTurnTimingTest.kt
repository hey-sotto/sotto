// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import com.doyledit.sotto.diagnostics.ServedBy
import com.doyledit.sotto.diagnostics.TurnEvent
import com.doyledit.sotto.diagnostics.TurnMode
import com.doyledit.sotto.diagnostics.TurnStage
import com.doyledit.sotto.diagnostics.TurnTimer
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** The conversation feeds the turn timer: first byte, outcome, and what served the turn (#464). */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationTurnTimingTest {
    private val dispatcher = StandardTestDispatcher()
    private val log = RecordingDiagnosticsLog()
    private var now = 1_000L
    private val timer = TurnTimer(log, wallClock = { now }, monotonicClock = { now })
    private val events = Channel<StreamEvent>(Channel.UNLIMITED)
    private val client =
        object : ChatCompletionsClient {
            override fun stream(
                messages: List<ChatMessage>,
                voice: Boolean,
                turnId: String?,
                binding: ChatBinding?,
                think: Boolean,
            ): Flow<StreamEvent> = events.receiveAsFlow()
        }

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private fun viewModel() =
        ConversationViewModel(
            client = client,
            projectsClient = StubProjectsClient,
            linkStatusSource = StubLinkStatusSource,
            sessionStore = InMemorySessionStateRepository(),
            turnTimer = timer,
        )

    private val turns get() = log.events.filterIsInstance<TurnEvent>()

    private fun ConversationViewModel.say(
        text: String,
        voice: Boolean = false,
    ) {
        onIntent(ConversationIntent.InputChanged(text))
        onIntent(ConversationIntent.Send(voice = voice))
    }

    @Test
    fun `a typed turn is timed and recorded when the reply completes`() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("hello")
            runCurrent()
            now = 1_400
            events.trySend(StreamEvent.Delta("Hi"))
            runCurrent()
            now = 2_000
            events.trySend(StreamEvent.Done)
            runCurrent()

            val event = turns.single()
            assertEquals(TurnMode.TYPED, event.mode)
            assertEquals(ServedBy.MAC, event.servedBy)
            assertTrue(event.ok)
            assertNull(event.failure)
        }

    @Test
    fun `a voice turn marks its first byte and waits for audio`() =
        runTest(dispatcher) {
            val vm = viewModel()
            timer.begin(TurnMode.VOICE_APP)
            timer.mark(TurnStage.FINAL_TRANSCRIPT)
            now = 1_500
            vm.say("hello", voice = true)
            runCurrent()
            now = 1_900
            events.trySend(StreamEvent.Delta("Hi"))
            events.trySend(StreamEvent.Done)
            runCurrent()
            assertTrue(turns.isEmpty())

            now = 2_300
            timer.mark(TurnStage.FIRST_AUDIO)

            val event = turns.single()
            assertEquals(900L, event.transcriptToFirstByteMillis)
            assertEquals(400L, event.firstByteToFirstAudioMillis)
        }

    @Test
    fun `a turn the phone answered is served on device`() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("hello")
            runCurrent()
            events.trySend(StreamEvent.ServedLocally)
            events.trySend(StreamEvent.Delta("Hi"))
            events.trySend(StreamEvent.Done)
            runCurrent()

            assertEquals(ServedBy.ON_DEVICE, turns.single().servedBy)
        }

    @Test
    fun `a failed turn records a fixed failure class and no message`() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("hello")
            runCurrent()
            events.trySend(StreamEvent.Failed("secret detail 10.0.0.5", TunnelingChatCompletionsClient.MAC_UNREACHABLE))
            runCurrent()

            val event = turns.single()
            assertFalse(event.ok)
            assertNotNull(event.failure)
            assertEquals(ServedBy.MAC, event.servedBy)
        }

    @Test
    fun `a stream that ends without done is a failed turn`() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("hello")
            runCurrent()
            events.close()
            runCurrent()

            val event = turns.single()
            assertFalse(event.ok)
            assertEquals(LinkFailure.DROPPED, event.failure)
        }

    @Test
    fun `selecting another project mid-stream records the turn as not ok and the next starts clean`() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("first")
            runCurrent()
            now = 1_200
            events.trySend(StreamEvent.Delta("Hi"))
            runCurrent()
            now = 1_500
            vm.onIntent(ConversationIntent.SelectProject("planning"))
            runCurrent()

            val first = turns.single()
            assertFalse(first.ok)
            assertNull(first.failure)

            now = 5_000
            vm.say("second")
            runCurrent()
            now = 5_300
            events.trySend(StreamEvent.Delta("Yo"))
            events.trySend(StreamEvent.Done)
            runCurrent()

            val second = turns.last()
            assertEquals(2, turns.size)
            assertTrue(second.ok)
            assertEquals(TurnMode.TYPED, second.mode)
        }

    @Test
    fun `a voice turn cancelled by the next send closes as not ok before the next begins`() =
        runTest(dispatcher) {
            val vm = viewModel()
            timer.begin(TurnMode.VOICE_APP)
            timer.mark(TurnStage.FINAL_TRANSCRIPT)
            vm.say("one", voice = true)
            runCurrent()
            events.trySend(StreamEvent.Delta("Hi"))
            runCurrent()
            timer.mark(TurnStage.FIRST_AUDIO)
            // Barge-in: the voice loop begins the next turn, then sends.
            timer.begin(TurnMode.VOICE_APP)
            timer.mark(TurnStage.FINAL_TRANSCRIPT)
            vm.say("two", voice = true)
            runCurrent()

            val first = turns.single()
            assertFalse(first.ok)
        }

    @Test
    fun `a reply still streaming at barge-in cannot write to the next turn`() =
        runTest(dispatcher) {
            val vm = viewModel()
            timer.begin(TurnMode.VOICE_APP)
            timer.mark(TurnStage.FINAL_TRANSCRIPT)
            vm.say("one", voice = true)
            runCurrent()
            // The owner holds to talk while reply A is still streaming.
            now = 2_000
            timer.begin(TurnMode.VOICE_APP)
            now = 2_500
            events.trySend(StreamEvent.Delta("still talking"))
            events.trySend(StreamEvent.ServedLocally)
            events.trySend(StreamEvent.Done)
            runCurrent()

            assertFalse(turns.single().ok)
            assertTrue(timer.isOpen)
            // B is finished through the view model, so its served-by is the view model's own: A's
            // stale ServedLocally must not leak into it.
            now = 3_000
            timer.mark(TurnStage.FINAL_TRANSCRIPT)
            vm.say("two", voice = true)
            runCurrent()
            events.trySend(StreamEvent.Done)
            runCurrent()
            timer.settle()
            val second = turns.last()
            assertEquals(2, turns.size)
            assertNull(second.transcriptToFirstByteMillis)
            assertEquals(ServedBy.MAC, second.servedBy)
        }

    @Test
    fun `switching chat with an unsent voice turn logs nothing`() =
        runTest(dispatcher) {
            val vm = viewModel()
            timer.begin(TurnMode.VOICE_APP)
            timer.mark(TurnStage.MIC_OPEN)

            vm.onIntent(ConversationIntent.SelectProject("planning"))
            runCurrent()

            assertTrue(turns.isEmpty())
        }

    @Test
    fun `clearing the view model records a turn still in flight as not ok`() =
        runTest(dispatcher) {
            val store = ViewModelStore()
            val factory = viewModelFactory { initializer { viewModel() } }
            val vm = ViewModelProvider(store, factory)[ConversationViewModel::class.java]
            vm.say("hello")
            runCurrent()

            store.clear()

            val event = turns.single()
            assertFalse(event.ok)
        }

    @Test
    fun `an on-device failure is not reported as served by the mac`() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("hello")
            runCurrent()
            events.trySend(StreamEvent.ServedLocally)
            runCurrent()
            events.close()
            runCurrent()

            val event = turns.single()
            assertFalse(event.ok)
            assertEquals(ServedBy.ON_DEVICE, event.servedBy)
        }
}
