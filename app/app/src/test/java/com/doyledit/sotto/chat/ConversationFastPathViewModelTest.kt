// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.fastpath.FakeFastPathHost
import com.doyledit.sotto.fastpath.FastPathCoordinator
import com.doyledit.sotto.fastpath.FastPathFixture
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.tools.ToolOutcome
import com.doyledit.sotto.transport.LinkStatus
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** A spoken request the phone matcher knows is answered on the phone and never reaches the Mac. */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationFastPathViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() = Dispatchers.setMain(dispatcher)

    @After
    fun tearDown() = Dispatchers.resetMain()

    /** Counts calls and answers each with a routed chat, so a first turn can bind the conversation. */
    private class CountingClient(private val projectId: String? = null) : ChatCompletionsClient {
        var calls = 0

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            calls++
            return flow {
                emit(StreamEvent.Routed(projectId, "chat-1"))
                emit(StreamEvent.Delta("Hi."))
                emit(StreamEvent.Done)
            }
        }
    }

    private val localServed = ActivityItem.served(ActivityItem.LOCAL_SERVED_LABEL)

    private val host = FakeFastPathHost()
    private val client = CountingClient()
    private val link = MutableLink(LinkStatus.Online)

    private class MutableLink(var status: LinkStatus) : com.doyledit.sotto.transport.LinkStatusSource {
        override fun status(): Flow<LinkStatus> = flowOf(status)
    }

    private fun viewModel(
        chat: ChatCompletionsClient = client,
        edge: Boolean = false,
    ) = ConversationViewModel(
        client = chat,
        projectsClient = StubProjectsClient,
        linkStatusSource = link,
        sessionStore = InMemorySessionStateRepository(),
        edgeReady = { edge },
        fastPath = FastPathCoordinator(FastPathFixture.matcher, FastPathFixture.replies, host),
    )

    private fun ConversationViewModel.say(
        shown: String,
        raw: String?,
    ) {
        onIntent(ConversationIntent.InputChanged(shown))
        onIntent(ConversationIntent.Send(voice = true, turnId = "turn-0001", rawTranscript = raw))
    }

    @Test
    fun a_spoken_timer_is_answered_on_the_phone_and_never_reaches_the_client() =
        runTest(dispatcher) {
            val vm = viewModel()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            val state = vm.state.value
            assertEquals(0, client.calls)
            assertEquals(1, host.executed.size)
            assertEquals(
                listOf(
                    ChatMessage(Role.User, "Set a timer for five minutes."),
                    ChatMessage(Role.Assistant, "Timer set for five minutes.", activity = listOf(localServed)),
                ),
                state.messages,
            )
            assertEquals(1, state.turnsStarted)
            assertFalse(state.isStreaming)
            assertEquals("", state.input)
            assertFalse(state.messages.last().servedOnDevice)
        }

    @Test
    fun fastPathReplyShowsOnlyTheLocalServedItem() =
        runTest(dispatcher) {
            val vm = viewModel()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            assertEquals(listOf(localServed), vm.state.value.messages.last().activity)
            assertEquals("Answered on the phone", localServed.label)
        }

    @Test
    fun a_media_key_that_worked_is_stored_but_marked_silent() =
        runTest(dispatcher) {
            val vm = viewModel()

            vm.say("Pause.", "pause")
            advanceUntilIdle()

            assertEquals(
                ChatMessage(Role.Assistant, "Paused.", silent = true, activity = listOf(localServed)),
                vm.state.value.messages.last(),
            )
            assertEquals(1, host.earcons)
        }

    @Test
    fun a_failed_action_is_answered_from_the_failure_template_and_never_retried_on_the_mac() =
        runTest(dispatcher) {
            host.outcome = ToolOutcome.Failed("no_alarm_app", "No clock app.")
            val vm = viewModel()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            assertEquals("I couldn't set that timer.", vm.state.value.messages.last().content)
            assertFalse(vm.state.value.messages.last().silent)
            assertEquals(0, client.calls)
            assertEquals(1, host.executed.size)
        }

    @Test
    fun a_covered_request_works_offline_with_no_phone_model() =
        runTest(dispatcher) {
            link.status = LinkStatus.Offline
            val vm = viewModel(edge = false)
            advanceUntilIdle()

            vm.say("What time is it?", "what time is it")
            advanceUntilIdle()

            assertEquals("It's 9:00 AM.", vm.state.value.messages.last().content)
            assertEquals(0, client.calls)
        }

    @Test
    fun the_loop_can_ask_whether_the_fast_path_will_take_a_transcript_before_it_refuses_the_send() =
        runTest(dispatcher) {
            link.status = LinkStatus.Offline
            val vm = viewModel(edge = false)
            advanceUntilIdle()

            assertTrue(vm.fastPathApplies("set a timer for five minutes"))
            assertFalse(vm.fastPathApplies("tell me a joke"))
            assertFalse(vm.fastPathApplies(null))
            assertTrue("a dry check never runs the tool", host.executed.isEmpty())
        }

    @Test
    fun a_typed_turn_never_uses_the_matcher() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.onIntent(ConversationIntent.InputChanged("set a timer for five minutes"))

            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(1, client.calls)
            assertTrue(host.executed.isEmpty())
        }

    @Test
    fun a_spoken_turn_with_no_raw_transcript_goes_to_the_mac() =
        runTest(dispatcher) {
            val vm = viewModel()

            vm.say("Set a timer for five minutes.", raw = null)
            advanceUntilIdle()

            assertEquals(1, client.calls)
            assertTrue(host.executed.isEmpty())
        }

    @Test
    fun the_settings_toggle_off_sends_a_covered_request_to_the_mac() =
        runTest(dispatcher) {
            host.on = false
            val vm = viewModel()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            assertEquals(1, client.calls)
            assertTrue(host.executed.isEmpty())
        }

    @Test
    fun a_request_the_matcher_does_not_know_goes_to_the_mac_as_usual() =
        runTest(dispatcher) {
            val vm = viewModel()

            vm.say("Don't set a timer for five minutes.", "don't set a timer for five minutes")
            advanceUntilIdle()

            assertEquals(1, client.calls)
            assertEquals("Hi.", vm.state.value.messages.last().content)
        }

    @Test
    fun an_unpaired_phone_sends_the_request_to_the_mac() = goesToTheMac { host.isPaired = false }

    @Test
    fun a_tool_the_gate_blocks_sends_the_request_to_the_mac() = goesToTheMac { host.block = FastPathStep.TOOL_OFF }

    @Test
    fun an_executor_that_is_not_ready_sends_the_request_to_the_mac() = goesToTheMac { host.ready = false }

    @Test
    fun a_conversation_bound_to_a_project_chat_sends_the_request_to_the_mac() =
        runTest(dispatcher) {
            val projectClient = CountingClient(projectId = "p-work")
            val vm = viewModel(projectClient)
            vm.onIntent(ConversationIntent.InputChanged("hello"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            assertEquals("p-work", vm.state.value.binding?.projectId)

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            assertTrue(host.executed.isEmpty())
            assertEquals(2, projectClient.calls)
            assertEquals("Hi.", vm.state.value.messages.last().content)
        }

    @Test
    fun a_chat_switch_while_the_action_runs_keeps_the_action_but_not_the_exchange() =
        runTest(dispatcher) {
            val vm = viewModel()
            host.hold = kotlinx.coroutines.CompletableDeferred()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()
            assertEquals(1, host.executed.size)

            vm.onIntent(ConversationIntent.SelectProject("p-other"))
            host.hold?.complete(Unit)
            advanceUntilIdle()

            assertTrue(vm.state.value.messages.isEmpty())
            assertEquals(1, host.executed.size)
        }

    @Test
    fun a_turn_that_is_still_streaming_sends_nothing_new_to_the_phone_matcher() =
        runTest(dispatcher) {
            val vm = viewModel(neverEnds())
            vm.onIntent(ConversationIntent.InputChanged("hello"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            assertTrue(host.executed.isEmpty())
        }

    private fun neverEnds(): ChatCompletionsClient =
        object : ChatCompletionsClient {
            override fun stream(
                messages: List<ChatMessage>,
                voice: Boolean,
                turnId: String?,
                binding: ChatBinding?,
                think: Boolean,
            ): Flow<StreamEvent> =
                flow {
                    emit(StreamEvent.Delta("..."))
                    kotlinx.coroutines.awaitCancellation()
                }
        }

    private fun goesToTheMac(setup: () -> Unit) =
        runTest(dispatcher) {
            setup()
            val vm = viewModel()

            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            assertEquals(1, client.calls)
            assertTrue(host.executed.isEmpty())
        }
}
