// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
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
}
