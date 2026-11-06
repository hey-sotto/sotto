// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.NoteInfo
import com.doyledit.sotto.projects.NotesView
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.projects.ProjectsRestClient
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for the chat-organization intents of [ConversationViewModel]: pin, keep, move
 * and share each send one PATCH and then re-read the list, a move to "No project" names the
 * default project's id, and opening a chat asks the Mac to warm its prompt.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationChatOrganizationViewModelTest {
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
                turnId: String?,
                binding: ChatBinding?,
            ): Flow<StreamEvent> = emptyFlow()
        }

    /** One PATCH the fake received, with exactly the fields the caller set. */
    private data class Update(
        val id: String,
        val pinned: Boolean? = null,
        val hidden: Boolean? = null,
        val shared: Boolean? = null,
        val projectId: String? = null,
    )

    private class FakeChatsClient(initial: List<Chat>) : ChatsClient {
        val store = initial.toMutableList()
        val updates = mutableListOf<Update>()
        val warmed = mutableListOf<String>()
        val listFilters = mutableListOf<HiddenFilter>()

        override suspend fun list(hidden: HiddenFilter): List<Chat> {
            listFilters += hidden
            return store.toList()
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = error("unused in this test")

        override suspend fun delete(id: String) = error("unused in this test")

        override suspend fun messages(id: String): List<ChatMessage> = emptyList()

        override suspend fun update(
            id: String,
            pinned: Boolean?,
            hidden: Boolean?,
            shared: Boolean?,
            projectId: String?,
        ): Chat {
            updates += Update(id, pinned, hidden, shared, projectId)
            val index = store.indexOfFirst { it.id == id }
            val old = store[index]
            val new =
                old.copy(
                    pinned = pinned ?: old.pinned,
                    hidden = hidden ?: old.hidden,
                    shared = shared ?: old.shared,
                    projectId = projectId ?: old.projectId,
                )
            store[index] = new
            return new
        }

        override suspend fun warm(id: String) {
            warmed += id
        }
    }

    private class FakeProjectsRestClient(var projects: List<ProjectInfo>) : ProjectsRestClient {
        var lists = 0
        var failReads = false

        override suspend fun list(): List<ProjectInfo> {
            lists++
            if (failReads) error("Mac unreachable")
            return projects
        }

        val created = mutableListOf<String>()
        var failCreate = false

        override suspend fun create(name: String): ProjectInfo {
            if (failCreate) error("the Mac rejected the project create (HTTP 500)")
            created += name
            return ProjectInfo(id = "p-$name", name = name).also { projects = projects + it }
        }

        override suspend fun rename(
            id: String,
            name: String,
        ): ProjectInfo = error("unused")

        override suspend fun setInstructions(
            id: String,
            text: String?,
        ): ProjectInfo = error("unused")

        override suspend fun delete(id: String) = error("unused")

        override suspend fun notes(id: String): NotesView = error("unused")

        override suspend fun editNote(
            id: String,
            content: String,
        ): NoteInfo = error("unused")

        override suspend fun deleteNote(id: String) = error("unused")
    }

    private val projects =
        listOf(
            ProjectInfo(id = "default-id", name = "default", isDefault = true),
            ProjectInfo(id = "p-work", name = "Work"),
        )

    private fun viewModel(
        chats: ChatsClient,
        projectsRest: ProjectsRestClient = FakeProjectsRestClient(projects),
        client: ChatCompletionsClient = idleChatClient,
    ) = ConversationViewModel(
        client = client,
        projectsClient = StubProjectsClient,
        linkStatusSource = StubLinkStatusSource,
        sessionStore = InMemorySessionStateRepository(),
        chatsClient = chats,
        projectsRestClient = projectsRest,
    )

    @Test
    fun keepSendsHiddenFalseAndRefreshes() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("wake", hidden = true, origin = "wake")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            val readsBefore = fake.listFilters.size

            vm.onIntent(ConversationIntent.KeepChat("wake"))
            advanceUntilIdle()

            assertEquals(listOf(Update("wake", hidden = false)), fake.updates)
            assertTrue("the list is read again after the change", fake.listFilters.size > readsBefore)
            // The drawer reads hidden chats too, so it can count the voice commands.
            assertTrue(fake.listFilters.all { it == HiddenFilter.ANY })
            assertEquals(false, vm.state.value.chats.single().hidden)
        }

    @Test
    fun moveToNoProjectUsesDefaultId() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", projectId = "p-work")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.MoveChat("c1", projectId = null))
            advanceUntilIdle()

            assertEquals(listOf(Update("c1", projectId = "default-id")), fake.updates)
            assertEquals("default-id", vm.state.value.chats.single().projectId)
        }

    @Test
    fun moveBeforeTheProjectsLoadedReadsThemFirst() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", projectId = "p-work")))
            val rest = FakeProjectsRestClient(projects)
            val vm = viewModel(fake, rest)

            vm.onIntent(ConversationIntent.MoveChat("c1", projectId = null))
            advanceUntilIdle()

            assertEquals(1, rest.lists)
            assertEquals(listOf(Update("c1", projectId = "default-id")), fake.updates)
        }

    @Test
    fun moveToNoProjectWithNoDefaultSendsNothing() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", projectId = "p-work")))
            val vm = viewModel(fake, FakeProjectsRestClient(listOf(ProjectInfo("p-work", "Work"))))
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.MoveChat("c1", projectId = null))
            advanceUntilIdle()

            assertTrue(fake.updates.isEmpty())
            assertEquals(MOVE_NO_DEFAULT, vm.state.value.error)
        }

    @Test
    fun movingTheOpenChatRebindsItsProject() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", projectId = "default-id")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("c1"))
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.MoveChat("c1", projectId = "p-work"))
            advanceUntilIdle()

            assertEquals(ChatBinding(chatId = "c1", projectId = "p-work"), vm.state.value.binding)
        }

    @Test
    fun pinAndShareSendOnlyTheirField() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", projectId = "p-work")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.PinChat("c1", pinned = true))
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SetShared("c1", shared = true))
            advanceUntilIdle()

            assertEquals(listOf(Update("c1", pinned = true), Update("c1", shared = true)), fake.updates)
            val chat = vm.state.value.chats.single()
            assertTrue(chat.pinned && chat.shared)
        }

    @Test
    fun pinHiddenChatAlsoKeepsIt() =
        runTest(dispatcher) {
            // Pinned lists only chats that are not hidden, so a pinned hidden chat would show
            // nowhere: one PATCH pins and keeps it.
            val fake = FakeChatsClient(listOf(Chat("wake", hidden = true, origin = "wake")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.PinChat("wake", pinned = true))
            advanceUntilIdle()

            assertEquals(listOf(Update("wake", pinned = true, hidden = false)), fake.updates)
            val chat = vm.state.value.chats.single()
            assertTrue(chat.pinned && !chat.hidden)
        }

    @Test
    fun selectChatWarmsIt() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1"), Chat("c2")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.SelectChat("c2"))
            advanceUntilIdle()
            // Tapping the chat that is already open changes nothing, so it does not warm again.
            vm.onIntent(ConversationIntent.SelectChat("c2"))
            advanceUntilIdle()

            assertEquals(listOf("c2"), fake.warmed)
            assertTrue(fake.updates.isEmpty())
        }

    @Test
    fun openingTheDrawerReReadsTheProjects() =
        runTest(dispatcher) {
            val rest = FakeProjectsRestClient(projects)
            val vm = viewModel(FakeChatsClient(emptyList()), rest)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            // A project created on the Mac after the workspace loaded.
            val created = projects + ProjectInfo(id = "p-new", name = "New")
            rest.projects = created

            vm.onIntent(ConversationIntent.DrawerOpened)
            advanceUntilIdle()

            assertEquals(2, rest.lists)
            assertEquals(created, vm.state.value.drawerProjects)
        }

    @Test
    fun aFailedProjectsReadKeepsTheLastGoodList() =
        runTest(dispatcher) {
            val rest = FakeProjectsRestClient(projects)
            val vm = viewModel(FakeChatsClient(emptyList()), rest)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            rest.failReads = true

            vm.onIntent(ConversationIntent.DrawerOpened)
            advanceUntilIdle()

            assertEquals(2, rest.lists)
            assertEquals(projects, vm.state.value.drawerProjects)
            assertNull("a failed drawer read is quiet", vm.state.value.error)
        }

    @Test
    fun openingTheDrawerReReadsTheChats() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(emptyList())
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            // A voice command made on the overlay after the workspace loaded.
            fake.store += Chat("wake", hidden = true, origin = "wake")

            vm.onIntent(ConversationIntent.DrawerOpened)
            advanceUntilIdle()

            assertEquals(2, fake.listFilters.size)
            assertEquals(listOf("wake"), vm.state.value.chats.map { it.id })
        }

    @Test
    fun createProjectReReadsTheProjects() =
        runTest(dispatcher) {
            val rest = FakeProjectsRestClient(projects)
            val vm = viewModel(FakeChatsClient(emptyList()), rest)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.CreateProject("  Trips "))
            advanceUntilIdle()

            assertEquals(listOf("Trips"), rest.created)
            assertEquals(2, rest.lists)
            assertEquals(listOf("default-id", "p-work", "p-Trips"), vm.state.value.drawerProjects.map { it.id })
        }

    @Test
    fun aFailedCreateSaysSoAndReadsNothing() =
        runTest(dispatcher) {
            val rest = FakeProjectsRestClient(projects).apply { failCreate = true }
            val vm = viewModel(FakeChatsClient(emptyList()), rest)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.CreateProject("Trips"))
            advanceUntilIdle()

            assertEquals("the Mac rejected the project create (HTTP 500)", vm.state.value.error)
            assertEquals(1, rest.lists)
        }

    @Test
    fun aProjectChangeReReadsTheListAndKeepsTheLastGoodOneOnFailure() =
        runTest(dispatcher) {
            val rest = FakeProjectsRestClient(projects)
            val fake = FakeChatsClient(emptyList())
            val vm = viewModel(fake, rest)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            rest.projects = listOf(projects[0], ProjectInfo(id = "p-work", name = "Work 2026"))
            vm.onIntent(ConversationIntent.ProjectsChanged)
            advanceUntilIdle()
            assertEquals("Work 2026", vm.state.value.drawerProjects[1].name)

            rest.failReads = true
            vm.onIntent(ConversationIntent.ProjectsChanged)
            advanceUntilIdle()

            assertEquals(3, rest.lists)
            assertEquals("Work 2026", vm.state.value.drawerProjects[1].name)
            assertNull("a failed re-read is quiet", vm.state.value.error)
        }

    @Test
    fun deletingTheOpenChatsProjectStartsANewChat() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c1", projectId = "p-work"), Chat("c2", projectId = "default-id")))
            val rest = FakeProjectsRestClient(projects)
            val vm = viewModel(fake, rest)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("c1"))
            advanceUntilIdle()

            fake.store.removeAll { it.projectId == "p-work" }
            rest.projects = listOf(projects[0])
            vm.onIntent(ConversationIntent.ProjectDeleted("p-work"))
            advanceUntilIdle()

            assertNull(vm.state.value.binding)
            assertEquals(listOf("c2"), vm.state.value.chats.map { it.id })
            assertEquals(listOf("default-id"), vm.state.value.drawerProjects.map { it.id })
        }

    @Test
    fun deletingAnotherProjectKeepsTheOpenChat() =
        runTest(dispatcher) {
            val fake = FakeChatsClient(listOf(Chat("c2", projectId = "default-id")))
            val vm = viewModel(fake)
            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.SelectChat("c2"))
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.ProjectDeleted("p-work"))
            advanceUntilIdle()

            assertEquals(ChatBinding("c2", "default-id"), vm.state.value.binding)
        }

    /** Echoes the chat the Mac created for the first turn, then finishes every turn. */
    private class EchoingCompletions : ChatCompletionsClient {
        val bindings = mutableListOf<ChatBinding?>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
        ): Flow<StreamEvent> {
            bindings += binding
            return flowOf(StreamEvent.Routed(projectId = "p-work", chatId = "c-new"), StreamEvent.Done)
        }
    }

    @Test
    fun theSecondTurnOfANewChatInAProjectGoesToTheEchoedChat() =
        runTest(dispatcher) {
            val completions = EchoingCompletions()
            val vm = viewModel(FakeChatsClient(emptyList()), client = completions)

            vm.onIntent(ConversationIntent.NewChatInProject("p-work"))
            vm.onIntent(ConversationIntent.InputChanged("Book the ferry"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.InputChanged("And the hotel"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(
                listOf(ChatBinding(chatId = null, projectId = "p-work"), ChatBinding("c-new", "p-work")),
                completions.bindings,
            )
        }

    @Test
    fun deletingTheProjectOfAnUnboundNewChatInItStartsOver() =
        runTest(dispatcher) {
            val vm = viewModel(FakeChatsClient(emptyList()))
            vm.onIntent(ConversationIntent.NewChatInProject("p-work"))

            vm.onIntent(ConversationIntent.ProjectDeleted("p-work"))
            advanceUntilIdle()

            assertNull(vm.state.value.binding)
            assertNull(vm.state.value.selectedChatProjectId)
        }

    @Test
    fun aNewChatInAProjectIsUnboundButNamesTheProject() =
        runTest(dispatcher) {
            val vm = viewModel(FakeChatsClient(emptyList()))

            vm.onIntent(ConversationIntent.NewChatInProject("p-work"))

            assertEquals(ChatBinding(chatId = null, projectId = "p-work"), vm.state.value.binding)
            assertNull(vm.state.value.selectedChatId)
        }

    @Test
    fun theDrawerProjectsComeFromTheRestClient() =
        runTest(dispatcher) {
            val vm = viewModel(FakeChatsClient(emptyList()))

            vm.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            assertEquals(projects, vm.state.value.drawerProjects)
            assertNull(vm.state.value.error)
        }
}
