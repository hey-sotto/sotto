// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The edges of keeping a conversation in one chat (issue #444): a chat the Mac no longer has
 * unbinds the conversation and gives the message back, a chat that is still loading cannot be
 * sent to, a chat that fails to load leaves the conversation unbound, and a turn that bound a
 * new chat shows it in the drawer even when the turn then failed.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationChatRecoveryViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    /** Records each turn's history and binding, and answers with the next scripted reply. */
    private class ScriptClient(private vararg val replies: List<StreamEvent>) : ChatCompletionsClient {
        val histories = mutableListOf<List<ChatMessage>>()
        val bindings = mutableListOf<ChatBinding?>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            histories += messages
            bindings += binding
            return flowOf(*replies.getOrElse(histories.size - 1) { replies.last() }.toTypedArray())
        }
    }

    /** A chats client whose transcript loads wait on a gate and may fail; it counts list reads. */
    private class GatedChats(private val listing: List<Chat>) : ChatsClient {
        var listCalls = 0
        private val gates = mutableMapOf<String, CompletableDeferred<List<ChatMessage>>>()

        fun gate(id: String) = gates.getOrPut(id) { CompletableDeferred() }

        override suspend fun list(hidden: HiddenFilter): List<Chat> {
            listCalls++
            return listing
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = Chat(id, title)

        override suspend fun delete(id: String) = Unit

        override suspend fun messages(id: String): List<ChatMessage> = gate(id).await()

        override suspend fun update(
            id: String,
            pinned: Boolean?,
            hidden: Boolean?,
            shared: Boolean?,
            projectId: String?,
        ): Chat = error("unused in this test")

        override suspend fun warm(id: String) = Unit
    }

    private val echoed = StreamEvent.Routed(projectId = "p-default", chatId = "c-1")
    private val trip = Chat("c-7", "Trip", projectId = "p-trips")
    private val tripTurns = listOf(ChatMessage(Role.User, "Plan Lisbon"), ChatMessage(Role.Assistant, "Sure."))

    private fun reply(
        text: String,
        vararg lead: StreamEvent,
    ): List<StreamEvent> {
        val body = listOf(StreamEvent.RoleStarted, StreamEvent.Delta(text), StreamEvent.Completed("stop"))
        return lead.toList() + body + StreamEvent.Done
    }

    private fun gone() = listOf(StreamEvent.Failed(CHAT_GONE_NOTICE, TunnelingChatCompletionsClient.CHAT_GONE))

    private fun viewModel(
        client: ChatCompletionsClient,
        chats: ChatsClient,
    ) = ConversationViewModel(
        client = client,
        projectsClient = StubProjectsClient,
        linkStatusSource = StubLinkStatusSource,
        sessionStore = InMemorySessionStateRepository(),
        chatsClient = chats,
    )

    private fun ConversationViewModel.say(
        text: String,
        voice: Boolean = false,
    ) {
        onIntent(ConversationIntent.InputChanged(text))
        onIntent(ConversationIntent.Send(voice = voice))
    }

    @Test
    fun aChatTheMacNoLongerHasUnbindsAndGivesTheMessageBack() =
        runTest(dispatcher) {
            val chats = GatedChats(emptyList())
            val client = ScriptClient(reply("Sure.", echoed), gone(), reply("Hi."))
            val vm = viewModel(client, chats)
            vm.say("Text Mom")
            advanceUntilIdle()
            val listsBefore = chats.listCalls

            vm.say("Send it to Dad instead")
            advanceUntilIdle()

            val state = vm.state.value
            assertNull(state.binding)
            assertTrue(state.messages.isEmpty())
            assertEquals("Send it to Dad instead", state.input)
            assertEquals(CHAT_GONE_NOTICE, state.error)
            assertFalse(state.isStreaming)
            assertTrue("the drawer drops the gone row", chats.listCalls > listsBefore)

            // Retry does not resend the old conversation anywhere; the user sends again.
            vm.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()
            assertEquals(2, client.histories.size)

            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            assertNull(client.bindings[2])
            assertEquals(listOf(ChatMessage(Role.User, "Send it to Dad instead")), client.histories[2])
        }

    @Test
    fun aSendWhileAChatLoadsIsRefusedTypedOrSpoken() =
        runTest(dispatcher) {
            val chats = GatedChats(listOf(trip))
            val client = ScriptClient(reply("Booked."))
            val vm = viewModel(client, chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            // runCurrent, not advanceUntilIdle, while a load is held: idling would run the
            // virtual clock past the load deadline and fail the load.
            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            runCurrent()
            assertEquals("c-7", vm.state.value.loadingChatId)
            assertTrue("the old transcript is not shown under the new chat", vm.state.value.messages.isEmpty())
            vm.say("And the hotel?")
            runCurrent()
            vm.say("And the hotel?", voice = true)
            runCurrent()

            assertFalse(vm.state.value.canSend)
            assertTrue(client.histories.isEmpty())

            chats.gate("c-7").complete(tripTurns)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertNull(vm.state.value.loadingChatId)
            assertEquals(tripTurns + ChatMessage(Role.User, "And the hotel?"), client.histories.single())
            assertEquals(ChatBinding("c-7", "p-trips"), client.bindings.single())
        }

    @Test
    fun aChatThatFailsToLoadLeavesTheConversationUnbound() =
        runTest(dispatcher) {
            val chats = GatedChats(listOf(trip))
            val vm = viewModel(ScriptClient(reply("Hi.")), chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            runCurrent()
            chats.gate("c-7").completeExceptionally(IllegalStateException("the Mac went away"))
            advanceUntilIdle()

            val state = vm.state.value
            assertNull(state.binding)
            assertNull(state.loadingChatId)
            assertTrue(state.messages.isEmpty())
            assertEquals(CHAT_LOAD_FAILED, state.error)
        }

    @Test
    fun aLoadThatLandsAfterNewChatIsDropped() =
        runTest(dispatcher) {
            val chats = GatedChats(listOf(trip))
            val vm = viewModel(ScriptClient(reply("Hi.")), chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            runCurrent()

            vm.onIntent(ConversationIntent.NewChat)
            chats.gate("c-7").complete(tripTurns)
            advanceUntilIdle()

            assertNull(vm.state.value.binding)
            assertNull(vm.state.value.loadingChatId)
            assertTrue(vm.state.value.messages.isEmpty())
        }

    @Test
    fun aProjectHistoryLoadNeverReplacesABoundChatsTranscript() {
        val bound = ConversationUiState(selectedChatId = "c-7", messages = tripTurns)
        val bucket = listOf(ChatMessage(Role.User, "something else"))

        val next = reduceHistoryLoaded(bound, null, bucket)

        assertEquals(tripTurns, next.messages)
        assertEquals(bucket, next.histories[null])
    }

    @Test
    fun selectingAProjectUnbindsTheConversation() {
        val bound =
            ConversationUiState(selectedChatId = "c-7", selectedChatProjectId = "p-trips", loadingChatId = "c-7")

        val next = reduceProjectSelected(bound, "p-other")

        assertNull(next.binding)
        assertNull(next.loadingChatId)
    }

    @Test
    fun anEchoBeforeAnEdgeReplyBindsTheChatTheMacStored() =
        runTest(dispatcher) {
            // The Mac stored the user message before the stream died, so the conversation stays
            // in that chat even though the phone's own model wrote the reply.
            val rerouted =
                listOf(echoed, StreamEvent.ServedLocally, StreamEvent.Delta("Offline."), StreamEvent.Completed("stop"))
            val client = ScriptClient(rerouted + StreamEvent.Done, reply("Back."))
            val vm = viewModel(client, GatedChats(emptyList()))

            vm.say("Text Mom")
            advanceUntilIdle()
            vm.say("Send it to Dad instead")
            advanceUntilIdle()

            assertEquals(ChatBinding("c-1", "p-default"), client.bindings[1])
        }

    @Test
    fun aTurnThatBoundANewChatAndFailedStillRefreshesTheDrawer() =
        runTest(dispatcher) {
            val chats = GatedChats(emptyList())
            val failed = listOf(echoed, StreamEvent.RoleStarted, StreamEvent.Failed("boom", null))
            val vm = viewModel(ScriptClient(failed), chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val before = chats.listCalls

            vm.say("Hello")
            advanceUntilIdle()

            assertEquals(before + 1, chats.listCalls)
        }

    @Test
    fun aFailedTurnThatBoundNothingDoesNotRefreshTheDrawer() =
        runTest(dispatcher) {
            val chats = GatedChats(emptyList())
            val vm = viewModel(ScriptClient(listOf(StreamEvent.Failed("boom", null))), chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val before = chats.listCalls

            vm.say("Hello")
            advanceUntilIdle()

            assertEquals(before, chats.listCalls)
        }

    @Test
    fun aChatGoneKeepsADraftTypedWhileTheTurnRan() {
        val streaming =
            ConversationUiState(
                selectedChatId = "c-1",
                messages = listOf(ChatMessage(Role.User, "Send it to Dad"), ChatMessage(Role.Assistant, "", true)),
                isStreaming = true,
                input = "and tell him I'm late",
            )

        val gone = StreamEvent.Failed(CHAT_GONE_NOTICE, TunnelingChatCompletionsClient.CHAT_GONE)

        val next = reduceStreamEvent(streaming, gone)

        assertEquals("and tell him I'm late", next.input)
        assertNull(next.binding)
    }

    @Test
    fun theChatGoneNoticeOffersNoRetry() {
        assertFalse(ConversationUiState(error = CHAT_GONE_NOTICE).canRetry)
        assertTrue(ConversationUiState(error = "the server returned HTTP 500").canRetry)
        assertFalse(ConversationUiState().canRetry)
    }

    /**
     * Fail a turn, then [leave] and press Retry. When [openTrip] is set the turn fails in the
     * opened "Trip" chat (already loaded); otherwise in an unbound conversation.
     */
    private fun TestScope.failedTurnThen(
        openTrip: Boolean = false,
        leave: (ConversationViewModel) -> Unit,
    ): ScriptClient {
        val chats = GatedChats(listOf(trip, Chat("c-8", "Other", projectId = "p-default")))
        chats.gate("c-7").complete(tripTurns)
        val client = ScriptClient(listOf(StreamEvent.Failed("boom", null)), reply("Hi."))
        val vm = viewModel(client, chats)
        vm.onIntent(ConversationIntent.LoadWorkspace)
        advanceUntilIdle()
        if (openTrip) {
            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            advanceUntilIdle()
        }
        vm.say("Text Mom")
        advanceUntilIdle()

        leave(vm)
        runCurrent()
        vm.onIntent(ConversationIntent.Retry)
        advanceUntilIdle()
        return client
    }

    @Test
    fun openingAnotherChatDropsTheFailedTurnsRetry() =
        runTest(dispatcher) {
            val client = failedTurnThen { vm -> vm.onIntent(ConversationIntent.SelectChat("c-8")) }

            assertEquals("the failed turn is never resent into another conversation", 1, client.histories.size)
        }

    @Test
    fun tappingTheOpenChatKeepsTheFailedTurnsRetry() =
        runTest(dispatcher) {
            val client = failedTurnThen(openTrip = true) { vm -> vm.onIntent(ConversationIntent.SelectChat("c-7")) }

            assertEquals(2, client.histories.size)
            assertEquals(client.histories[0], client.histories[1])
        }

    @Test
    fun newChatDropsTheFailedTurnsRetry() =
        runTest(dispatcher) {
            val client = failedTurnThen { vm -> vm.onIntent(ConversationIntent.NewChat) }

            assertEquals(1, client.histories.size)
        }

    @Test
    fun deletingTheOpenChatDropsTheFailedTurnsRetry() =
        runTest(dispatcher) {
            val client = failedTurnThen(openTrip = true) { vm -> vm.onIntent(ConversationIntent.DeleteChat("c-7")) }

            assertEquals(1, client.histories.size)
        }

    @Test
    fun deletingAnotherChatKeepsTheFailedTurnsRetry() =
        runTest(dispatcher) {
            val client = failedTurnThen(openTrip = true) { vm -> vm.onIntent(ConversationIntent.DeleteChat("c-8")) }

            assertEquals(2, client.histories.size)
            assertEquals(ChatBinding("c-7", "p-trips"), client.bindings[1])
        }

    @Test
    fun aChatLoadThatNeverAnswersFailsAfterItsDeadline() =
        runTest(dispatcher) {
            // A hung load would otherwise block sending, and keep voice mode's mic closed, for
            // good. Past the deadline it fails like any other load.
            val chats = GatedChats(listOf(trip))
            val vm = viewModel(ScriptClient(reply("Hi.")), chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            advanceTimeBy(CHAT_LOAD_TIMEOUT_MS - 1)
            runCurrent()
            assertEquals("still loading just before the deadline", "c-7", vm.state.value.loadingChatId)

            advanceTimeBy(2)
            runCurrent()

            val state = vm.state.value
            assertNull(state.binding)
            assertNull(state.loadingChatId)
            assertEquals(CHAT_LOAD_FAILED, state.error)
            assertEquals(15_000L, CHAT_LOAD_TIMEOUT_MS)
        }
}
