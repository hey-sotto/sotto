// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/**
 * A conversation stays in one chat on the Mac (issue #444): it adopts the chat and project
 * ids the Mac echoes on its first turn and sends both on every later turn, a drawer chat
 * binds the conversation to it, New chat is lazy (no ids, no `POST /v1/chats`), deleting the
 * open chat unbinds, and a turn the phone answered itself leaves the binding alone.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationChatThreadViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    /** One call the conversation made to the completions client. */
    private data class Sent(
        val messages: List<ChatMessage>,
        val voice: Boolean,
        val turnId: String?,
        val binding: ChatBinding?,
    )

    /** Records each turn's arguments and answers it with the next scripted reply. */
    private class ThreadClient(private vararg val replies: List<StreamEvent>) : ChatCompletionsClient {
        val sent = mutableListOf<Sent>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
        ): Flow<StreamEvent> = stream(messages, voice, null, null)

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
        ): Flow<StreamEvent> {
            sent += Sent(messages, voice, turnId, binding)
            return flowOf(*replies.getOrElse(sent.size - 1) { replies.last() }.toTypedArray())
        }
    }

    /** A chats client that counts creates and serves fixed listings and transcripts. */
    private class RecordingChatsClient(
        private var listing: List<Chat> = emptyList(),
        private val transcripts: Map<String, List<ChatMessage>> = emptyMap(),
    ) : ChatsClient {
        var creates = 0
        val deleted = mutableListOf<String>()

        override suspend fun list(): List<Chat> = listing

        override suspend fun create(title: String?): Chat {
            creates++
            return Chat("created$creates")
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = Chat(id, title)

        override suspend fun delete(id: String) {
            deleted += id
            listing = listing.filterNot { it.id == id }
        }

        override suspend fun messages(id: String): List<ChatMessage> = transcripts[id].orEmpty()
    }

    private fun reply(
        text: String,
        routed: StreamEvent.Routed? = null,
    ): List<StreamEvent> =
        listOfNotNull(
            routed,
            StreamEvent.RoleStarted,
            StreamEvent.Delta(text),
            StreamEvent.Completed("stop"),
            StreamEvent.Done,
        )

    private fun localReply(text: String): List<StreamEvent> =
        listOf(StreamEvent.ServedLocally, StreamEvent.Delta(text), StreamEvent.Completed("stop"), StreamEvent.Done)

    private fun viewModel(
        client: ChatCompletionsClient,
        chats: ChatsClient = RecordingChatsClient(),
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
        turnId: String? = null,
    ) {
        onIntent(ConversationIntent.InputChanged(text))
        onIntent(ConversationIntent.Send(voice = voice, turnId = turnId))
    }

    private val echoed = StreamEvent.Routed(projectId = "p-default", chatId = "c-1")
    private val boundToC1 = ChatBinding(chatId = "c-1", projectId = "p-default")

    @Test
    fun theSecondSendCarriesTheIdsTheMacEchoedOnTheFirst() =
        runTest(dispatcher) {
            val client = ThreadClient(reply("Sure.", echoed), reply("Done."))
            val vm = viewModel(client)

            vm.say("Text Mom that I'm on my way")
            advanceUntilIdle()
            vm.say("Send it to Dad instead")
            advanceUntilIdle()

            assertNull(client.sent[0].binding)
            assertEquals(boundToC1, client.sent[1].binding)
            assertEquals("c-1", vm.state.value.selectedChatId)
        }

    @Test
    fun theEchoedIdsAreAdoptedEvenWhenTheTurnThenFails() =
        runTest(dispatcher) {
            // The Mac created the chat and stored the user message before the stream died, so
            // the next send must go to that chat rather than start another one.
            val failed = listOf(echoed, StreamEvent.RoleStarted, StreamEvent.Failed("boom", null))
            val client = ThreadClient(failed, reply("Ok."))
            val vm = viewModel(client)

            vm.say("Hello")
            advanceUntilIdle()
            vm.say("Hello again")
            advanceUntilIdle()

            assertEquals(boundToC1, client.sent[1].binding)
        }

    @Test
    fun aRetryResendsOnTheBoundChat() =
        runTest(dispatcher) {
            val failed = listOf(echoed, StreamEvent.Failed("boom", null))
            val client = ThreadClient(failed, reply("Ok."))
            val vm = viewModel(client)

            vm.say("Hello")
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()

            assertEquals(boundToC1, client.sent[1].binding)
            assertEquals(client.sent[0].messages, client.sent[1].messages)
        }

    @Test
    fun openingADrawerChatBindsTheConversationToIt() =
        runTest(dispatcher) {
            val earlier = listOf(ChatMessage(Role.User, "hi"), ChatMessage(Role.Assistant, "hello"))
            val chats =
                RecordingChatsClient(
                    listing = listOf(Chat("c-7", "Trip", 2.0, projectId = "p-trips")),
                    transcripts = mapOf("c-7" to earlier),
                )
            val client = ThreadClient(reply("Sure."))
            val vm = viewModel(client, chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            advanceUntilIdle()
            vm.say("And the hotel?")
            advanceUntilIdle()

            assertEquals(ChatBinding(chatId = "c-7", projectId = "p-trips"), client.sent.single().binding)
            assertEquals(earlier + ChatMessage(Role.User, "And the hotel?"), client.sent.single().messages)
        }

    @Test
    fun newChatSendsNoIdsAndCreatesNothingOnTheMac() =
        runTest(dispatcher) {
            val chats = RecordingChatsClient()
            val client = ThreadClient(reply("Sure.", echoed), reply("Hi there."))
            val vm = viewModel(client, chats)
            vm.say("First conversation")
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.NewChat)
            advanceUntilIdle()

            assertNull(vm.state.value.selectedChatId)
            assertEquals(emptyList<ChatMessage>(), vm.state.value.messages)
            assertEquals(0, chats.creates)

            vm.say("A fresh topic")
            advanceUntilIdle()

            assertNull(client.sent[1].binding)
            assertEquals(listOf(ChatMessage(Role.User, "A fresh topic")), client.sent[1].messages)
            assertEquals(0, chats.creates)
        }

    @Test
    fun deletingTheOpenChatUnbindsTheConversation() =
        runTest(dispatcher) {
            val chats = RecordingChatsClient(listing = listOf(Chat("c-1", "Mom", projectId = "p-default")))
            val client = ThreadClient(reply("Sure.", echoed), reply("New one."))
            val vm = viewModel(client, chats)
            vm.say("Text Mom")
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.DeleteChat("c-1"))
            advanceUntilIdle()
            vm.say("Something else")
            advanceUntilIdle()

            assertEquals(listOf("c-1"), chats.deleted)
            assertNull(vm.state.value.binding)
            assertNull(client.sent[1].binding)
        }

    @Test
    fun anEdgeModelReplyLeavesTheBindingAlone() =
        runTest(dispatcher) {
            val client = ThreadClient(reply("Sure.", echoed), localReply("Offline answer."), reply("Back."))
            val vm = viewModel(client)
            vm.say("Text Mom")
            advanceUntilIdle()

            vm.say("What time is it?")
            advanceUntilIdle()
            vm.say("Send it to Dad instead")
            advanceUntilIdle()

            assertEquals(boundToC1, client.sent[1].binding)
            assertEquals(boundToC1, client.sent[2].binding)
            assertEquals(boundToC1, vm.state.value.binding)
        }

    @Test
    fun anEdgeModelReplyLeavesAnUnboundConversationUnbound() =
        runTest(dispatcher) {
            val client = ThreadClient(localReply("Offline answer."), reply("Back."))
            val vm = viewModel(client)

            vm.say("What time is it?")
            advanceUntilIdle()
            vm.say("And tomorrow?")
            advanceUntilIdle()

            assertNull(client.sent[1].binding)
        }

    @Test
    fun voiceModeSendsOnTheOpenChat() =
        runTest(dispatcher) {
            // In-app voice mode drives this same ViewModel, so a spoken turn after a typed one
            // lands in the chat the typed turn created.
            val client = ThreadClient(reply("Sure.", echoed), reply("Done."))
            val vm = viewModel(client)
            vm.say("Text Mom that I'm on my way")
            advanceUntilIdle()

            vm.say("Send it to Dad instead", voice = true, turnId = "0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e")
            advanceUntilIdle()

            assertEquals(true, client.sent[1].voice)
            assertEquals(boundToC1, client.sent[1].binding)
        }

    @Test
    fun voiceModeSendsOnADrawerChat() =
        runTest(dispatcher) {
            val chats = RecordingChatsClient(listing = listOf(Chat("c-7", "Trip", projectId = "p-trips")))
            val client = ThreadClient(reply("Sure."))
            val vm = viewModel(client, chats)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("c-7"))
            advanceUntilIdle()

            vm.say("Book it", voice = true, turnId = "0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e")
            advanceUntilIdle()

            assertEquals(ChatBinding(chatId = "c-7", projectId = "p-trips"), client.sent.single().binding)
        }

    @Test
    fun anOverlaySessionReusesItsOwnChatAndANewSessionDoesNot() =
        runTest(dispatcher) {
            // Each wake-word overlay session builds its own ConversationViewModel (its own
            // ViewModelStore), so a session is one conversation: its follow-ups reuse the chat
            // its first turn created, and the next wake starts unbound.
            val firstSession = ThreadClient(reply("Sure.", echoed), reply("Done."))
            val first = viewModel(firstSession)
            first.say("Text Mom", voice = true, turnId = "11111111-aaaa")
            advanceUntilIdle()
            first.say("Actually Dad", voice = true, turnId = "22222222-bbbb")
            advanceUntilIdle()

            val secondSession = ThreadClient(reply("Sunny."))
            val second = viewModel(secondSession)
            second.say("What's the weather?", voice = true, turnId = "33333333-cccc")
            advanceUntilIdle()

            assertNull(firstSession.sent[0].binding)
            assertEquals(boundToC1, firstSession.sent[1].binding)
            assertNull(secondSession.sent.single().binding)
        }

    @Test
    fun aRoutingEchoForAnotherChatDoesNotRebindAnOpenChat() {
        val open = ConversationUiState(selectedChatId = "c-7", selectedChatProjectId = "p-trips")

        val next = reduceStreamEvent(open, StreamEvent.Routed(projectId = "p-default", chatId = "c-1"))

        assertEquals(ChatBinding(chatId = "c-7", projectId = "p-trips"), next.binding)
    }

    @Test
    fun aRoutingEchoWithNoChatLeavesTheConversationUnbound() {
        val next = reduceStreamEvent(ConversationUiState(), StreamEvent.Routed(projectId = "p-default", chatId = null))

        assertNull(next.binding)
    }
}
