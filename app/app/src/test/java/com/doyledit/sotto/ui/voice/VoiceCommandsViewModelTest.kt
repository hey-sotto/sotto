// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.voice

import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.ChatsClient
import com.doyledit.sotto.chat.HiddenFilter
import com.doyledit.sotto.chat.Role
import com.doyledit.sotto.ui.conversation.ChatAction
import com.doyledit.sotto.ui.conversation.ChatMenuItem
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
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
 * Unit tests for [VoiceCommandsViewModel]: the hidden voice chats listed newest first, Keep,
 * Pin and Delete each changing the chat on the Mac and re-reading the list, and opening one
 * to read it never promoting it.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class VoiceCommandsViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private data class Update(val id: String, val pinned: Boolean?, val hidden: Boolean?)

    private class FakeChatsClient(initial: List<Chat>) : ChatsClient {
        val store = initial.toMutableList()
        val updates = mutableListOf<Update>()
        val deleted = mutableListOf<String>()
        val listFilters = mutableListOf<HiddenFilter>()
        var messagesById: Map<String, List<ChatMessage>> = emptyMap()
        var listFailure: Throwable? = null
        var deleteFailure: Throwable? = null

        override suspend fun list(hidden: HiddenFilter): List<Chat> {
            listFilters += hidden
            listFailure?.let { throw it }
            return when (hidden) {
                HiddenFilter.ONLY -> store.filter { it.hidden }
                HiddenFilter.EXCLUDE -> store.filterNot { it.hidden }
                HiddenFilter.ANY -> store.toList()
            }
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = error("unused in this test")

        override suspend fun delete(id: String) {
            deleteFailure?.let { throw it }
            deleted += id
            store.removeAll { it.id == id }
        }

        override suspend fun messages(id: String): List<ChatMessage> = messagesById[id].orEmpty()

        override suspend fun update(
            id: String,
            pinned: Boolean?,
            hidden: Boolean?,
            shared: Boolean?,
            projectId: String?,
        ): Chat {
            updates += Update(id, pinned, hidden)
            val index = store.indexOfFirst { it.id == id }
            val new = store[index].copy(pinned = pinned ?: store[index].pinned, hidden = hidden ?: store[index].hidden)
            store[index] = new
            return new
        }

        override suspend fun warm(id: String) = Unit
    }

    private val older = Chat("older", title = "Timer", origin = "wake", hidden = true, lastActivityAt = 1.0)
    private val newer = Chat("newer", title = "Weather", origin = "wake", hidden = true, lastActivityAt = 5.0)

    @Test
    fun listsHiddenChatsNewestFirst() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(older, newer, Chat("visible", lastActivityAt = 9.0)))
            val vm = VoiceCommandsViewModel(fake)

            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            assertEquals(listOf("newer", "older"), vm.state.value.chats.map { it.id })
            assertEquals(listOf(HiddenFilter.ONLY), fake.listFilters)
            assertTrue(!vm.state.value.loading)
        }

    @Test
    fun voiceListOpenDoesNotPromote() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(older, newer))
            fake.messagesById =
                mapOf("newer" to listOf(ChatMessage(Role.User, "weather"), ChatMessage(Role.Assistant, "Sunny.")))
            val vm = VoiceCommandsViewModel(fake)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            vm.onIntent(VoiceCommandsIntent.Open("newer"))
            advanceUntilIdle()

            val state = vm.state.value
            assertEquals("newer", state.openChat?.id)
            assertEquals(fake.messagesById["newer"], state.transcript)
            assertTrue("reading a voice command never sends a PATCH", fake.updates.isEmpty())
            assertTrue(fake.store.single { it.id == "newer" }.hidden)

            vm.onIntent(VoiceCommandsIntent.Close)
            assertNull(vm.state.value.openChat)
            assertEquals(listOf("newer", "older"), vm.state.value.chats.map { it.id })
        }

    @Test
    fun keepSendsHiddenFalseAndDropsItFromTheList() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(older, newer))
            val vm = VoiceCommandsViewModel(fake)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            vm.onIntent(VoiceCommandsIntent.Keep("older"))
            advanceUntilIdle()

            assertEquals(listOf(Update("older", pinned = null, hidden = false)), fake.updates)
            assertEquals(listOf("newer"), vm.state.value.chats.map { it.id })
            assertEquals(2, fake.listFilters.size)
        }

    @Test
    fun pinAlsoKeepsSoThePinShows() =
        runTest(dispatcher) {
            // A pinned chat that stayed hidden would show nowhere: Pinned lists visible chats only.
            val fake = FakeChatsClient(listOf(older, newer))
            val vm = VoiceCommandsViewModel(fake)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            vm.onIntent(VoiceCommandsIntent.Pin("newer"))
            advanceUntilIdle()

            assertEquals(listOf(Update("newer", pinned = true, hidden = false)), fake.updates)
            assertEquals(listOf("older"), vm.state.value.chats.map { it.id })
        }

    @Test
    fun deleteRemovesTheChat() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(older, newer))
            val vm = VoiceCommandsViewModel(fake)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            vm.onIntent(VoiceCommandsIntent.Delete("newer"))
            advanceUntilIdle()

            assertEquals(listOf("newer"), fake.deleted)
            assertEquals(listOf("older"), vm.state.value.chats.map { it.id })
        }

    @Test
    fun aFailedLoadSurfacesAnError() =
        runTest(dispatcher) {
            val failing =
                object : ChatsClient by FakeChatsClient(emptyList()) {
                    override suspend fun list(hidden: HiddenFilter): List<Chat> = error("Mac unreachable")
                }
            val vm = VoiceCommandsViewModel(failing)

            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            assertEquals("Mac unreachable", vm.state.value.error)
            assertTrue(!vm.state.value.loading)
        }

    @Test
    fun aFailedTranscriptLoadShowsAnErrorAndCanGoBack() =
        runTest(dispatcher) {
            val failing =
                object : ChatsClient by FakeChatsClient(listOf(older, newer)) {
                    override suspend fun messages(id: String): List<ChatMessage> = error("Mac unreachable")
                }
            val vm = VoiceCommandsViewModel(failing)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            vm.onIntent(VoiceCommandsIntent.Open("newer"))
            advanceUntilIdle()

            val open = vm.state.value
            assertEquals("newer", open.openChat?.id)
            assertEquals("Mac unreachable", open.transcriptError)
            assertTrue(!open.transcriptLoading)
            // The list's own error stays clear: the failure belongs to the transcript view.
            assertNull(open.error)

            vm.onIntent(VoiceCommandsIntent.Close)

            val closed = vm.state.value
            assertNull(closed.openChat)
            assertNull(closed.transcriptError)
            assertEquals(listOf("newer", "older"), closed.chats.map { it.id })
        }

    @Test
    fun theVoiceMenuIsKeepPinDelete() {
        assertEquals(listOf(ChatMenuItem.Keep, ChatMenuItem.Pin, ChatMenuItem.Delete), VOICE_COMMAND_MENU.items)
        assertTrue(VOICE_COMMAND_MENU.moveTargets.isEmpty())
    }

    @Test
    fun voiceMenuActionsBecomeTheirIntents() {
        assertEquals(VoiceCommandsIntent.Keep("c"), voiceCommandIntent("c", ChatAction.Keep))
        assertEquals(VoiceCommandsIntent.Pin("c"), voiceCommandIntent("c", ChatAction.SetPinned(true)))
        assertEquals(VoiceCommandsIntent.Delete("c"), voiceCommandIntent("c", ChatAction.Delete))
        assertNull(voiceCommandIntent("c", ChatAction.Rename("x")))
    }

    @Test
    fun aFailedLoadOffersRetryWhichReadsAgain() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(older)).apply { listFailure = IllegalStateException("tunnel down") }
            val vm = VoiceCommandsViewModel(fake)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            assertEquals("tunnel down", vm.state.value.error)
            assertTrue(vm.state.value.loadFailed)

            fake.listFailure = null
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()

            assertEquals(listOf("older"), vm.state.value.chats.map { it.id })
            assertNull(vm.state.value.error)
            assertFalse(vm.state.value.loadFailed)
        }

    @Test
    fun aFailedChangeOffersNoRetry() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(older))
            val vm = VoiceCommandsViewModel(fake)
            vm.onIntent(VoiceCommandsIntent.Load)
            advanceUntilIdle()
            fake.deleteFailure = IllegalStateException("the Mac rejected the chat delete (HTTP 500)")

            vm.onIntent(VoiceCommandsIntent.Delete("older"))
            advanceUntilIdle()

            assertEquals("the Mac rejected the chat delete (HTTP 500)", vm.state.value.error)
            assertFalse(vm.state.value.loadFailed)
        }
}
