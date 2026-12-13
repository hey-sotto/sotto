// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ChatBinding
import com.doyledit.sotto.chat.ChatCompletionsClient
import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.ChatsClient
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.chat.HiddenFilter
import com.doyledit.sotto.chat.RestHttpException
import com.doyledit.sotto.chat.StreamEvent
import com.doyledit.sotto.projects.NoteInfo
import com.doyledit.sotto.projects.NotesView
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.projects.ProjectsRestClient
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.projects.StubProjectsRestClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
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
import java.io.IOException

/**
 * Unit tests for [ProjectViewModel]: the project screen reads the project, its chats and its
 * notes; renames it, edits its instructions and deletes it; edits and deletes notes (each
 * followed by a fresh notes read, so the meter follows); and hands "New chat in this project"
 * and a note group's chat to the conversation, whose turn then names the project.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ProjectViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeProjects(
        var projects: MutableList<ProjectInfo> = mutableListOf(ProjectInfo("p1", "Trips", "Be brief.")),
        var notes: MutableList<NoteInfo> =
            mutableListOf(
                NoteInfo("n1", "c1", "Launch", "Moved to June.", createdAt = 10.0),
                NoteInfo("n2", "c1", "Launch", "Budget is 10k.", createdAt = 20.0),
            ),
    ) : ProjectsRestClient {
        val calls = mutableListOf<String>()
        var notesFailure: Throwable? = null
        var editFailure: Throwable? = null
        var projectFailure: Throwable? = null
        var listFailure: Throwable? = null

        override suspend fun list(): List<ProjectInfo> {
            listFailure?.let { throw it }
            return projects.toList()
        }

        override suspend fun create(name: String): ProjectInfo = error("unused")

        override suspend fun rename(
            id: String,
            name: String,
        ): ProjectInfo {
            calls += "rename $id $name"
            projectFailure?.let { throw it }
            return replace(id) { it.copy(name = name) }
        }

        override suspend fun setInstructions(
            id: String,
            text: String?,
        ): ProjectInfo {
            calls += "instructions $id $text"
            return replace(id) { it.copy(instructions = text) }
        }

        override suspend fun delete(id: String) {
            calls += "delete $id"
            projectFailure?.let { throw it }
            projects.removeAll { it.id == id }
        }

        override suspend fun notes(id: String): NotesView {
            notesFailure?.let { throw it }
            return NotesView(notes.toList(), tokensUsed = notes.sumOf { it.content.length } / 4, tokenCap = 600)
        }

        override suspend fun editNote(
            id: String,
            content: String,
        ): NoteInfo {
            calls += "edit $id $content"
            editFailure?.let { throw it }
            val index = notes.indexOfFirst { it.id == id }
            notes[index] = notes[index].copy(content = content, ownerEdited = true)
            return notes[index]
        }

        override suspend fun deleteNote(id: String) {
            calls += "deleteNote $id"
            notes.removeAll { it.id == id }
        }

        private fun replace(
            id: String,
            change: (ProjectInfo) -> ProjectInfo,
        ): ProjectInfo {
            val index = projects.indexOfFirst { it.id == id }
            projects[index] = change(projects[index])
            return projects[index]
        }
    }

    private class FakeChats(private val chats: List<Chat>) : ChatsClient {
        val reads = mutableListOf<String>()

        override suspend fun list(hidden: HiddenFilter): List<Chat> {
            reads += "all ${hidden.wire}"
            return chats
        }

        override suspend fun listInProject(
            projectId: String,
            hidden: HiddenFilter,
        ): List<Chat> {
            reads += "project $projectId ${hidden.wire}"
            return chats.filter { it.projectId == projectId }
        }

        override suspend fun rename(
            id: String,
            title: String?,
        ): Chat = error("unused")

        override suspend fun delete(id: String) = error("unused")

        override suspend fun messages(id: String): List<ChatMessage> = emptyList()

        override suspend fun update(
            id: String,
            pinned: Boolean?,
            hidden: Boolean?,
            shared: Boolean?,
            projectId: String?,
        ): Chat = error("unused")

        override suspend fun warm(id: String) = Unit
    }

    private val chats =
        listOf(
            Chat("c1", "Launch", projectId = "p1", shared = true, lastActivityAt = 5.0),
            Chat("c2", "Side idea", projectId = "p1", lastActivityAt = 9.0),
            Chat("c3", "Elsewhere", projectId = "p2", lastActivityAt = 7.0),
            Chat("c4", "Voice", projectId = "p1", hidden = true, lastActivityAt = 8.0),
        )

    private fun TestScope.loaded(
        projects: ProjectsRestClient = FakeProjects(),
        chatsClient: FakeChats = FakeChats(chats),
    ): Pair<ProjectViewModel, List<ProjectEffect>> {
        val vm = ProjectViewModel("p1", projects, chatsClient)
        val effects = mutableListOf<ProjectEffect>()
        // Unconfined, so each effect is collected the moment it is sent (advanceUntilIdle does
        // not wait on background work).
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) { vm.effects.collect { effects += it } }
        vm.onIntent(ProjectIntent.Load)
        advanceUntilIdle()
        return vm to effects
    }

    @Test
    fun loadShowsTheProjectItsListedChatsAndItsGroupedNotes() =
        runTest(dispatcher) {
            val (vm, _) = loaded()
            val state = vm.state.value

            assertEquals("Trips", state.project?.name)
            assertEquals(listOf("c2", "c1"), state.chats.map { it.id })
            // A delete takes the hidden voice chat in the project too, so the dialog counts it.
            assertEquals(3, state.chatsDeletedWithIt)
            assertEquals(listOf("n2", "n1"), state.noteGroups.single().notes.map { it.id })
            assertEquals("Notes use 7 of 600 tokens", state.meter)
        }

    @Test
    fun editNoteRefreshesMeter() =
        runTest(dispatcher) {
            val projects = FakeProjects()
            val (vm, _) = loaded(projects)

            vm.onIntent(ProjectIntent.StartEditNote("n1"))
            assertEquals("Moved to June.", vm.state.value.noteEdit?.draft)
            vm.onIntent(ProjectIntent.EditDraftChanged("  The launch moved to the second week of June.\n"))
            vm.onIntent(ProjectIntent.SaveNote)
            advanceUntilIdle()

            assertEquals("edit n1 The launch moved to the second week of June.", projects.calls.single())
            assertNull(vm.state.value.noteEdit)
            assertEquals("Notes use 14 of 600 tokens", vm.state.value.meter)
            assertTrue(vm.state.value.noteGroups.single().notes.any { it.ownerEdited })
        }

    @Test
    fun aFailedNoteSaveKeepsTheTextAndSaysWhy() =
        runTest(dispatcher) {
            val projects =
                FakeProjects().apply { editFailure = IllegalStateException("the Mac rejected the note edit") }
            val (vm, _) = loaded(projects)

            vm.onIntent(ProjectIntent.StartEditNote("n1"))
            vm.onIntent(ProjectIntent.EditDraftChanged("Moved to July."))
            vm.onIntent(ProjectIntent.SaveNote)
            advanceUntilIdle()

            val edit = vm.state.value.noteEdit
            assertNotNull(edit)
            assertEquals("Moved to July.", edit?.draft)
            assertEquals("the Mac rejected the note edit", edit?.error)
        }

    @Test
    fun aNoteOverTheLimitOrBlankIsRefusedBeforeAnyRequest() =
        runTest(dispatcher) {
            val projects = FakeProjects()
            val (vm, _) = loaded(projects)

            vm.onIntent(ProjectIntent.StartEditNote("n1"))
            vm.onIntent(ProjectIntent.EditDraftChanged("a".repeat(NOTE_CONTENT_LIMIT + 1)))
            vm.onIntent(ProjectIntent.SaveNote)
            advanceUntilIdle()
            assertEquals("A note can be at most 500 characters.", vm.state.value.noteEdit?.error)

            vm.onIntent(ProjectIntent.EditDraftChanged("  "))
            vm.onIntent(ProjectIntent.SaveNote)
            advanceUntilIdle()
            assertEquals("A note cannot be empty. To remove it, delete it.", vm.state.value.noteEdit?.error)
            assertTrue(projects.calls.isEmpty())
        }

    @Test
    fun deleteNoteRemovesIt() =
        runTest(dispatcher) {
            val projects = FakeProjects()
            val (vm, _) = loaded(projects)

            vm.onIntent(ProjectIntent.DeleteNote("n2"))
            advanceUntilIdle()

            assertEquals(listOf("deleteNote n2"), projects.calls)
            assertEquals(listOf("n1"), vm.state.value.noteGroups.single().notes.map { it.id })
            assertEquals("Notes use 3 of 600 tokens", vm.state.value.meter)
        }

    @Test
    fun renameAndInstructionsSaved() =
        runTest(dispatcher) {
            val projects = FakeProjects()
            val (vm, effects) = loaded(projects)

            vm.onIntent(ProjectIntent.Rename("  Trips 2026 "))
            advanceUntilIdle()
            vm.onIntent(ProjectIntent.SetInstructions("Plan in metric."))
            advanceUntilIdle()
            vm.onIntent(ProjectIntent.SetInstructions("   "))
            advanceUntilIdle()

            assertEquals(
                listOf("rename p1 Trips 2026", "instructions p1 Plan in metric.", "instructions p1 null"),
                projects.calls,
            )
            assertEquals(ProjectInfo("p1", "Trips 2026", null), vm.state.value.project)
            // Every project change tells the drawer to read its projects again.
            assertEquals(List(3) { ProjectEffect.ProjectsChanged }, effects)
        }

    @Test
    fun aBlankNameIsRefusedBeforeAnyRequest() =
        runTest(dispatcher) {
            val projects = FakeProjects()
            val (vm, effects) = loaded(projects)

            vm.onIntent(ProjectIntent.Rename("   "))
            advanceUntilIdle()

            assertTrue(projects.calls.isEmpty())
            assertEquals("A project needs a name.", vm.state.value.error)
            assertTrue(effects.isEmpty())
        }

    @Test
    fun theDefaultProjectsOwnNameIsRefusedBeforeAnyRequest() =
        runTest(dispatcher) {
            // A project named "default" with no instructions reads as a leftover default copy,
            // so the phone would hide it the moment the rename landed.
            val projects = FakeProjects()
            val (vm, effects) = loaded(projects)

            vm.onIntent(ProjectIntent.Rename(" default "))
            advanceUntilIdle()

            assertTrue(projects.calls.isEmpty())
            assertEquals(PROJECT_NAME_RESERVED, vm.state.value.error)
            assertTrue(effects.isEmpty())
        }

    @Test
    fun deletingTheProjectLeavesTheScreen() =
        runTest(dispatcher) {
            val projects = FakeProjects()
            val (vm, effects) = loaded(projects)

            vm.onIntent(ProjectIntent.Delete)
            advanceUntilIdle()

            assertEquals(listOf("delete p1"), projects.calls)
            assertEquals(listOf<ProjectEffect>(ProjectEffect.Gone("p1")), effects)
        }

    @Test
    fun aNotes404ForAnUnknownProjectLeavesTheScreen() =
        runTest(dispatcher) {
            val projects =
                FakeProjects().apply {
                    notesFailure = RestHttpException(404, "not_found", "project_id", "unknown project: p1")
                }
            val (vm, effects) = loaded(projects)

            assertEquals(listOf<ProjectEffect>(ProjectEffect.Gone("p1")), effects)
            assertNull(vm.state.value.notesNotice)
        }

    @Test
    fun aProjectChangeThatFindsTheProjectGoneLeavesTheScreen() =
        runTest(dispatcher) {
            val gone = RestHttpException(404, "not_found", "project_id", "unknown project: p1")
            val projects = FakeProjects().apply { projectFailure = gone }
            val (vm, effects) = loaded(projects)

            vm.onIntent(ProjectIntent.Rename("Trips 2"))
            advanceUntilIdle()
            vm.onIntent(ProjectIntent.Delete)
            advanceUntilIdle()

            assertEquals(listOf<ProjectEffect>(ProjectEffect.Gone("p1"), ProjectEffect.Gone("p1")), effects)
            assertNull(vm.state.value.error)
        }

    @Test
    fun anUnknownNoteIsAnErrorNotALeave() =
        runTest(dispatcher) {
            val projects =
                FakeProjects().apply {
                    editFailure = RestHttpException(404, "not_found", "note_id", "unknown note: n1")
                }
            val (vm, effects) = loaded(projects)

            vm.onIntent(ProjectIntent.StartEditNote("n1"))
            vm.onIntent(ProjectIntent.SaveNote)
            advanceUntilIdle()

            assertTrue(effects.isEmpty())
            assertNotNull(vm.state.value.noteEdit?.error)
        }

    @Test
    fun aNotes404WithNoSottoEnvelopeIsAnOlderMac() =
        runTest(dispatcher) {
            val projects = FakeProjects().apply { notesFailure = RestHttpException(404, null, null, "Not Found") }
            val (vm, effects) = loaded(projects)

            assertTrue(effects.isEmpty())
            assertEquals(OLDER_MAC_NOTICE, vm.state.value.notesNotice)
            assertNull(vm.state.value.error)
            assertNull(vm.state.value.meter)
        }

    @Test
    fun theScreenReadsOnlyItsOwnProjectsChats() =
        runTest(dispatcher) {
            val chatsClient = FakeChats(chats)
            loaded(chatsClient = chatsClient)

            // One filtered read (hidden chats too, for the delete count), never every chat.
            assertEquals(listOf("project p1 any"), chatsClient.reads)
        }

    @Test
    fun anUnpairedPhoneStaysAndSaysToPair() =
        runTest(dispatcher) {
            val (vm, effects) = loaded(StubProjectsRestClient)

            assertTrue("no Mac is not a deleted project", effects.isEmpty())
            assertEquals(PROJECT_NOT_PAIRED, vm.state.value.error)
            assertTrue(vm.state.value.loadFailed)
            assertNull(vm.state.value.project)
        }

    @Test
    fun anUnreachableMacStaysAndSaysToReconnect() =
        runTest(dispatcher) {
            val projects = FakeProjects().apply { listFailure = IOException("broken pipe") }
            val (vm, effects) = loaded(projects)

            assertTrue(effects.isEmpty())
            assertEquals(PROJECT_UNREACHABLE, vm.state.value.error)
            assertTrue(vm.state.value.loadFailed)
        }

    @Test
    fun aReadTheMacRefusedSaysWhatItAnswered() =
        runTest(dispatcher) {
            // The type says the Mac answered, whatever the message: no prefix is matched.
            val refused = RestHttpException(500, null, null, null, "the Mac rejected the project read (HTTP 500)")
            val projects = FakeProjects().apply { listFailure = refused }
            val (vm, effects) = loaded(projects)

            assertTrue(effects.isEmpty())
            assertEquals("the Mac rejected the project read (HTTP 500)", vm.state.value.error)
            assertTrue(vm.state.value.loadFailed)
        }

    @Test
    fun aFailureThatOnlySoundsLikeARefusalIsUnreachable() =
        runTest(dispatcher) {
            // A transport fault worded like a refusal is still a Mac that could not be reached.
            val worded = IllegalStateException("the Mac returned HTTP 500 listing projects")
            val projects = FakeProjects().apply { listFailure = worded }
            val (vm, _) = loaded(projects)

            assertEquals(PROJECT_UNREACHABLE, vm.state.value.error)
        }

    @Test
    fun retryAfterAFailedLoadReadsTheProjectAgain() =
        runTest(dispatcher) {
            val projects = FakeProjects().apply { listFailure = IOException("broken pipe") }
            val (vm, _) = loaded(projects)

            projects.listFailure = null
            vm.onIntent(ProjectIntent.Load)
            advanceUntilIdle()

            assertEquals("Trips", vm.state.value.project?.name)
            assertNull(vm.state.value.error)
            assertFalse(vm.state.value.loadFailed)
        }

    @Test
    fun aFailedChangeOffersNoRetry() =
        runTest(dispatcher) {
            val projects = FakeProjects().apply { projectFailure = IllegalStateException("the Mac rejected it") }
            val (vm, _) = loaded(projects)

            vm.onIntent(ProjectIntent.Rename("Trips 2"))
            advanceUntilIdle()

            assertEquals("the Mac rejected it", vm.state.value.error)
            assertFalse(vm.state.value.loadFailed)
        }

    @Test
    fun aProjectMissingFromTheListingLeavesTheScreen() =
        runTest(dispatcher) {
            val (_, effects) = loaded(FakeProjects(projects = mutableListOf()))

            assertEquals(listOf<ProjectEffect>(ProjectEffect.Gone("p1")), effects)
        }

    /** Records the binding of each turn and finishes it at once. */
    private class RecordingCompletions : ChatCompletionsClient {
        val bindings = mutableListOf<ChatBinding?>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            bindings += binding
            return flowOf(StreamEvent.Done)
        }
    }

    private fun conversation(completions: ChatCompletionsClient) =
        ConversationViewModel(
            completions,
            StubProjectsClient,
            StubLinkStatusSource,
            InMemorySessionStateRepository(),
        )

    /** Apply the conversation intent a project effect becomes, as the nav host does. */
    private fun ConversationViewModel.receive(effect: ProjectEffect) {
        conversationIntents(effect).forEach(::onIntent)
    }

    @Test
    fun newChatInProjectSendsProjectId() =
        runTest(dispatcher) {
            val (vm, effects) = loaded()
            val completions = RecordingCompletions()
            val chat = conversation(completions)

            vm.onIntent(ProjectIntent.NewChat)
            advanceUntilIdle()
            chat.receive(effects.single())
            chat.onIntent(ConversationIntent.InputChanged("Book the ferry"))
            chat.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(ProjectEffect.NewChat("p1"), effects.single())
            assertEquals(ChatBinding(chatId = null, projectId = "p1"), completions.bindings.single())
        }

    @Test
    fun aNoteGroupsChatOpensBoundUnderTheProject() =
        runTest(dispatcher) {
            val (vm, effects) = loaded()
            val completions = RecordingCompletions()
            val chat = conversation(completions)

            vm.onIntent(ProjectIntent.OpenChat("c1"))
            advanceUntilIdle()
            chat.receive(effects.single())
            advanceUntilIdle()
            chat.onIntent(ConversationIntent.InputChanged("And the hotel?"))
            chat.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            // The conversation's own list has never heard of c1: the project comes from here.
            assertEquals(ProjectEffect.OpenChat("c1", "p1"), effects.single())
            assertEquals(ChatBinding(chatId = "c1", projectId = "p1"), completions.bindings.single())
        }
}
