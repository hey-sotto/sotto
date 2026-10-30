// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for the chat-management half of [ConversationViewModel] (issue #227),
 * driven by a fake [ChatsClient] and an idle completions client: the drawer's recents
 * load from the Mac, New chat creates and opens a real chat, delete removes it (and
 * resets to an empty New chat when the open chat is the one deleted), rename updates the
 * title, and selecting a chat makes its transcript visible.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationChatManagementViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private val idleChatClient =
        object : ChatCompletionsClient {
            override fun stream(
                messages: List<ChatMessage>,
                voice: Boolean,
            ): Flow<StreamEvent> = emptyFlow()
        }

    private class FakeChatsClient(initial: List<Chat> = emptyList()) : ChatsClient {
        private val store = initial.toMutableList()
        val deleted = mutableListOf<String>()
        val renamed = mutableListOf<Pair<String, String?>>()
        var messagesById: Map<String, List<ChatMessage>> = emptyMap()
        private var nextId = 0

        override suspend fun list(): List<Chat> = store.toList()

        override suspend fun create(title: String?): Chat {
            val chat = Chat(id = "new${nextId++}", title = title?.ifBlank { null })
            store.add(0, chat)
            return chat
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat {
            renamed += id to title
            return Chat(id = id, title = title?.ifBlank { null })
        }

        override suspend fun delete(id: String) {
            deleted += id
            store.removeAll { it.id == id }
        }

        override suspend fun messages(id: String): List<ChatMessage> = messagesById[id].orEmpty()
    }

    /**
     * A [ChatsClient] whose [messages] load for each chat id suspends until the test
     * releases its gate, so a test can force two transcript loads to resolve in a chosen
     * order and reproduce a switch-while-loading race.
     */
    private class GatedChatsClient(initial: List<Chat>) : ChatsClient {
        private val store = initial.toMutableList()
        var messagesById: Map<String, List<ChatMessage>> = emptyMap()
        var createdChat: Chat = Chat(id = "new", title = "New")
        private val gates = mutableMapOf<String, CompletableDeferred<Unit>>()
        private val createGate = CompletableDeferred<Unit>()

        private fun gate(id: String) = gates.getOrPut(id) { CompletableDeferred() }

        fun release(id: String) {
            gate(id).complete(Unit)
        }

        fun releaseCreate() {
            createGate.complete(Unit)
        }

        override suspend fun list(): List<Chat> = store.toList()

        override suspend fun create(title: String?): Chat {
            createGate.await()
            store.add(0, createdChat)
            return createdChat
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = error("unused in this test")

        override suspend fun delete(id: String) = error("unused in this test")

        override suspend fun messages(id: String): List<ChatMessage> {
            gate(id).await()
            return messagesById[id].orEmpty()
        }
    }

    private fun viewModel(chats: ChatsClient) =
        ConversationViewModel(
            client = idleChatClient,
            projectsClient = StubProjectsClient,
            linkStatusSource = StubLinkStatusSource,
            sessionStore = InMemorySessionStateRepository(),
            chatsClient = chats,
        )

    @Test
    fun loadWorkspaceLoadsRealChats() =
        runTest(dispatcher) {
            val chats = listOf(Chat("c1", "Groceries", 2.0), Chat("c2", null, 1.0))
            val vm = viewModel(FakeChatsClient(chats))

            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            assertEquals(chats, vm.state.value.chats)
        }

    @Test
    fun newChatCreatesARealChatAndOpensItEmpty() =
        runTest(dispatcher) {
            val fake = FakeChatsClient()
            val vm = viewModel(fake)

            vm.onIntent(ConversationIntent.NewChat)
            advanceUntilIdle()

            val state = vm.state.value
            assertNotNull(state.selectedChatId)
            assertEquals(state.selectedChatId, state.chats.first().id)
            assertTrue(state.messages.isEmpty())
        }

    @Test
    fun deleteRemovesTheChatFromTheMacAndTheList() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", "Keep"), Chat("c2", "Drop")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.DeleteChat("c2"))
            advanceUntilIdle()

            assertEquals(listOf("c2"), fake.deleted)
            assertEquals(listOf(Chat("c1", "Keep")), vm.state.value.chats)
        }

    @Test
    fun deletingTheOpenChatResetsToAnEmptyNewChat() =
        runTest(dispatcher) {
            val fake = FakeChatsClient()
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.NewChat)
            advanceUntilIdle()
            val openId = vm.state.value.selectedChatId!!

            vm.onIntent(ConversationIntent.DeleteChat(openId))
            advanceUntilIdle()

            assertNull(vm.state.value.selectedChatId)
            assertTrue(vm.state.value.messages.isEmpty())
            assertTrue(vm.state.value.chats.none { it.id == openId })
        }

    @Test
    fun deletingTheOpenChatClearsAnInFlightStreamingFlag() {
        // A turn was streaming in the open chat when the user deleted it; the fresh New
        // chat view must not stay stuck with the composer disabled (isStreaming true).
        val state = ConversationUiState(selectedChatId = "c1", isStreaming = true, chats = listOf(Chat("c1")))

        val next = reduceChatDeleted(state, "c1")

        assertNull(next.selectedChatId)
        assertTrue(next.messages.isEmpty())
        assertEquals(false, next.isStreaming)
    }

    @Test
    fun renameUpdatesTheChatTitle() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", "Old")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.RenameChat("c1", "New name"))
            advanceUntilIdle()

            assertEquals(listOf("c1" to "New name"), fake.renamed)
            assertEquals("New name", vm.state.value.chats.first { it.id == "c1" }.title)
        }

    @Test
    fun selectingAChatLoadsItsTranscript() =
        runTest(dispatcher) {
            val turns = listOf(ChatMessage(Role.User, "hi"), ChatMessage(Role.Assistant, "hello"))
            val fake = FakeChatsClient(listOf(Chat("c1", "Chat")))
            fake.messagesById = mapOf("c1" to turns)
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.SelectChat("c1"))
            advanceUntilIdle()

            assertEquals("c1", vm.state.value.selectedChatId)
            assertEquals(turns, vm.state.value.messages)
        }

    @Test
    fun switchingChatsIgnoresTheLateTranscriptOfThePreviousChat() =
        runTest(dispatcher) {
            // Open chat "a" (its transcript load is held), switch to "b" before "a"
            // resolves, then let the stale "a" load finish last. The transcript must stay
            // "b"'s: a late load may only apply while its chat is still selected.
            val aTurns = listOf(ChatMessage(Role.Assistant, "from A"))
            val bTurns = listOf(ChatMessage(Role.Assistant, "from B"))
            val gated = GatedChatsClient(listOf(Chat("a", "A"), Chat("b", "B")))
            gated.messagesById = mapOf("a" to aTurns, "b" to bTurns)
            val vm = viewModel(gated)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.SelectChat("a"))
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("b"))
            advanceUntilIdle()

            gated.release("b")
            advanceUntilIdle()
            gated.release("a")
            advanceUntilIdle()

            assertEquals("b", vm.state.value.selectedChatId)
            assertEquals(bTurns, vm.state.value.messages)
        }

    @Test
    fun creatingAChatDoesNotStealSelectionWhenTheUserHasSwitchedAway() =
        runTest(dispatcher) {
            // Tap New chat (its server round-trip is held), then open recent "a" before the
            // create resolves. When the create finally lands it must appear in recents but
            // must not yank the user off "a" onto the empty new chat.
            val aTurns = listOf(ChatMessage(Role.Assistant, "from A"))
            val gated = GatedChatsClient(listOf(Chat("a", "A")))
            gated.messagesById = mapOf("a" to aTurns)
            gated.createdChat = Chat("new", "New")
            val vm = viewModel(gated)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.NewChat)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("a"))
            advanceUntilIdle()

            gated.release("a")
            advanceUntilIdle()
            gated.releaseCreate()
            advanceUntilIdle()

            assertEquals("a", vm.state.value.selectedChatId)
            assertEquals(aTurns, vm.state.value.messages)
            assertTrue(vm.state.value.chats.any { it.id == "new" })
        }

    /**
     * A [ChatsClient] whose listing is whatever the test sets, counting each read, so a
     * test can see the drawer re-read the list and pick up a title the Mac wrote (#396).
     */
    private class CountingChatsClient(var listing: List<Chat>) : ChatsClient {
        var listCalls = 0
        var failList = false

        override suspend fun list(): List<Chat> {
            listCalls++
            if (failList) error("the Mac went away")
            return listing
        }

        override suspend fun create(title: String?): Chat = error("unused in this test")

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = error("unused in this test")

        override suspend fun delete(id: String) = error("unused in this test")

        override suspend fun messages(id: String): List<ChatMessage> = emptyList()
    }

    private fun turnClient(vararg events: StreamEvent) =
        object : ChatCompletionsClient {
            override fun stream(
                messages: List<ChatMessage>,
                voice: Boolean,
            ): Flow<StreamEvent> = flowOf(*events)
        }

    private fun viewModel(
        chats: ChatsClient,
        completions: ChatCompletionsClient,
    ) = ConversationViewModel(
        client = completions,
        projectsClient = StubProjectsClient,
        linkStatusSource = StubLinkStatusSource,
        sessionStore = InMemorySessionStateRepository(),
        chatsClient = chats,
    )

    private val completedTurn =
        arrayOf(
            StreamEvent.RoleStarted,
            StreamEvent.Delta("Pack light layers."),
            StreamEvent.Completed("stop"),
            StreamEvent.Done,
        )

    @Test
    fun aCompletedTurnReReadsTheChatListOnce() =
        runTest(dispatcher) {
            // The Mac creates the chat and titles it during the turn, so the drawer only
            // learns the title by reading the list again once the turn is done.
            val chats = CountingChatsClient(emptyList())
            val vm = viewModel(chats, turnClient(*completedTurn))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val before = chats.listCalls
            chats.listing = listOf(Chat("c1", "Lisbon weekend trip", 1.0))

            vm.onIntent(ConversationIntent.InputChanged("Help me plan a weekend in Lisbon"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(before + 1, chats.listCalls)
            assertEquals(listOf(Chat("c1", "Lisbon weekend trip", 1.0)), vm.state.value.chats)
        }

    @Test
    fun aTurnThePhoneAnsweredItselfDoesNotReReadTheChatList() =
        runTest(dispatcher) {
            // An on-device answer never reached the Mac, so there is nothing new to list.
            val chats = CountingChatsClient(emptyList())
            val vm = viewModel(chats, turnClient(StreamEvent.ServedLocally, *completedTurn))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val before = chats.listCalls

            vm.onIntent(ConversationIntent.InputChanged("Hi"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(before, chats.listCalls)
        }

    @Test
    fun aFailedTurnDoesNotReReadTheChatList() =
        runTest(dispatcher) {
            val chats = CountingChatsClient(emptyList())
            val vm = viewModel(chats, turnClient(StreamEvent.RoleStarted, StreamEvent.Failed("boom", null)))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val before = chats.listCalls

            vm.onIntent(ConversationIntent.InputChanged("Hi"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(before, chats.listCalls)
        }

    @Test
    fun aFailedReReadAfterATurnShowsNoError() =
        runTest(dispatcher) {
            // The reply already landed; a list read that fails afterwards is not worth a
            // banner over a turn that worked. The drawer keeps what it had.
            val kept = listOf(Chat("c0", "Earlier", 1.0))
            val chats = CountingChatsClient(kept)
            val vm = viewModel(chats, turnClient(*completedTurn))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            chats.failList = true

            vm.onIntent(ConversationIntent.InputChanged("Hi"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertNull(vm.state.value.error)
            assertEquals(kept, vm.state.value.chats)
        }

    /**
     * A [ChatsClient] whose [list] reads the listing when it is called but can be held
     * before it answers, so a test can land a delete or rename while a re-read is in
     * flight and then let that now stale read finish (#396).
     */
    private class StaleListChatsClient(var listing: List<Chat>) : ChatsClient {
        private val held = ArrayDeque<CompletableDeferred<Unit>>()

        /** Hold the next [list] call until the returned gate completes. */
        fun holdNextList(): CompletableDeferred<Unit> = CompletableDeferred<Unit>().also { held.addLast(it) }

        override suspend fun list(): List<Chat> {
            val snapshot = listing
            held.removeFirstOrNull()?.await()
            return snapshot
        }

        override suspend fun create(title: String?): Chat = error("unused in this test")

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat {
            listing = listing.map { if (it.id == id) it.copy(title = title) else it }
            return Chat(id, title)
        }

        override suspend fun delete(id: String) {
            listing = listing.filterNot { it.id == id }
        }

        override suspend fun messages(id: String): List<ChatMessage> = emptyList()
    }

    @Test
    fun aReReadThatStartedBeforeADeleteDoesNotBringTheChatBack() =
        runTest(dispatcher) {
            val chats = StaleListChatsClient(listOf(Chat("c1", "Old"), Chat("c2", "Keep")))
            val vm = viewModel(chats, turnClient(*completedTurn))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val gate = chats.holdNextList()

            // The turn's re-read reads the listing with c1 still in it, then waits.
            vm.onIntent(ConversationIntent.InputChanged("Hi"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.DeleteChat("c1"))
            advanceUntilIdle()
            gate.complete(Unit)
            advanceUntilIdle()

            assertEquals(listOf(Chat("c2", "Keep")), vm.state.value.chats)
        }

    @Test
    fun aReReadThatStartedBeforeARenameDoesNotRevertIt() =
        runTest(dispatcher) {
            val chats = StaleListChatsClient(listOf(Chat("c1", "Old")))
            val vm = viewModel(chats, turnClient(*completedTurn))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val gate = chats.holdNextList()

            vm.onIntent(ConversationIntent.InputChanged("Hi"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.RenameChat("c1", "Mine"))
            advanceUntilIdle()
            gate.complete(Unit)
            advanceUntilIdle()

            assertEquals(listOf(Chat("c1", "Mine")), vm.state.value.chats)
        }

    @Test
    fun anOlderReReadThatAnswersLastDoesNotOverwriteANewerOne() =
        runTest(dispatcher) {
            val chats = StaleListChatsClient(emptyList())
            val vm = viewModel(chats, turnClient(*completedTurn))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            // The first turn's re-read sees only its chat and is held; the second turn's
            // re-read sees both and answers first.
            chats.listing = listOf(Chat("c1", "First"))
            val gate = chats.holdNextList()
            vm.onIntent(ConversationIntent.InputChanged("One"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            chats.listing = listOf(Chat("c2", "Second"), Chat("c1", "First"))
            vm.onIntent(ConversationIntent.InputChanged("Two"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            gate.complete(Unit)
            advanceUntilIdle()

            assertEquals(listOf(Chat("c2", "Second"), Chat("c1", "First")), vm.state.value.chats)
        }
}
