// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import android.content.Context
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ChatsClient
import com.doyledit.sotto.chat.HiddenFilter
import com.doyledit.sotto.chat.PairingAwareChatsClient
import com.doyledit.sotto.chat.RestHttpException
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.projects.MacNotPairedException
import com.doyledit.sotto.projects.NotesView
import com.doyledit.sotto.projects.PairingAwareProjectsRestClient
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.projects.ProjectsRestClient
import com.doyledit.sotto.projects.isReservedProjectName
import com.doyledit.sotto.projects.normalizedNote
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** The most characters a project name may hold (data-and-rest.md 3.1). */
const val PROJECT_NAME_LIMIT: Int = 200

/** Why a project cannot be named "default" ([isReservedProjectName]). */
const val PROJECT_NAME_RESERVED: String = "\"default\" is your Mac's own project name. Pick another name."

/** What the project screen says when the phone is not paired with a Mac. */
const val PROJECT_NOT_PAIRED: String = "This phone is not paired with a Mac. Pair in Settings, then try again."

/** What the project screen says when its Mac cannot be reached. */
const val PROJECT_UNREACHABLE: String = "Could not reach your Mac. Check the connection, then try again."

/** What the notes section says when the Mac predates project notes (a bare 404 on the route). */
const val OLDER_MAC_NOTICE: String =
    "Your Mac is older than this app and keeps no project notes. Update Sotto on your Mac."

/**
 * The note being edited: the owner's text is held here, not in the dialog, so a failed save
 * keeps it and says why.
 *
 * @property noteId the note being edited.
 * @property draft the text as typed.
 * @property error why the last save did not land, or null.
 * @property saving true while the save is in flight.
 */
data class NoteEdit(
    val noteId: String,
    val draft: String,
    val error: String? = null,
    val saving: Boolean = false,
)

/**
 * The project screen's state.
 *
 * @property project the project, or null until it is read.
 * @property loading true until the first read lands.
 * @property chats the project's listed chats (hidden voice chats are left out), newest first.
 * @property chatsDeletedWithIt how many chats a delete takes with it: every chat in the
 *     project, hidden voice chats included, since the Mac's cascade removes them all.
 * @property noteGroups the notes grouped by source chat ([groupNotes]).
 * @property tokensUsed the notes block's estimated size.
 * @property tokenCap the cap it is held under.
 * @property notesLoaded true once the notes were read, which is when the meter shows.
 * @property notesNotice a quiet notice in place of the notes (an older Mac), or null.
 * @property error a failure to show, cleared by the next successful action.
 * @property loadFailed true when the last read of the project failed, so the screen offers
 *     Retry (a failed change says why and needs none: the owner just does it again).
 * @property noteEdit the note edit dialog, or null when it is closed.
 */
data class ProjectUiState(
    val project: ProjectInfo? = null,
    val loading: Boolean = true,
    val chats: List<Chat> = emptyList(),
    val chatsDeletedWithIt: Int = 0,
    val noteGroups: List<NoteGroup> = emptyList(),
    val tokensUsed: Int = 0,
    val tokenCap: Int = NOTES_TOKEN_CAP,
    val notesLoaded: Boolean = false,
    val notesNotice: String? = null,
    val error: String? = null,
    val loadFailed: Boolean = false,
    val noteEdit: NoteEdit? = null,
) {
    /** The meter line, or null before the notes are read (or on a Mac without notes). */
    val meter: String?
        get() = if (notesLoaded) notesMeter(tokensUsed, tokenCap) else null
}

/** What the project screen asks of its ViewModel. */
sealed interface ProjectIntent {
    /** Read the project, its chats and its notes (on show, and from Retry after a failed read). */
    data object Load : ProjectIntent

    /** Rename the project (trimmed; a blank name is refused). */
    data class Rename(val name: String) : ProjectIntent

    /** Set the project's instructions; blank clears them. */
    data class SetInstructions(val text: String) : ProjectIntent

    /** Delete the project and, on the Mac, every chat in it (already confirmed). */
    data object Delete : ProjectIntent

    /** Open the note edit dialog on a note, seeded with its text. */
    data class StartEditNote(val noteId: String) : ProjectIntent

    /** The text in the note edit dialog changed. */
    data class EditDraftChanged(val text: String) : ProjectIntent

    /** Save the note edit dialog's text. */
    data object SaveNote : ProjectIntent

    /** Close the note edit dialog without saving. */
    data object CancelEditNote : ProjectIntent

    /** Delete a note (already confirmed). */
    data class DeleteNote(val noteId: String) : ProjectIntent

    /** Start a new chat inside this project, in the conversation. */
    data object NewChat : ProjectIntent

    /** Open one of this project's chats (a listed chat, or a note group's source) in the conversation. */
    data class OpenChat(val chatId: String) : ProjectIntent
}

/** One-shot results the screen hands to navigation. */
sealed interface ProjectEffect {
    /** Open [chatId] in the conversation, bound under [projectId]. */
    data class OpenChat(val chatId: String, val projectId: String) : ProjectEffect

    /** Start an unbound conversation whose first send names [projectId]. */
    data class NewChat(val projectId: String) : ProjectEffect

    /** The project's name or instructions changed: the drawer reads its projects again. */
    data object ProjectsChanged : ProjectEffect

    /** The project is gone (deleted here, or found missing): leave the screen. */
    data class Gone(val projectId: String) : ProjectEffect
}

/**
 * Drives the project screen: one project's name, instructions, notes (grouped by the chat they
 * came from) and chats (docs/specs/data-and-rest.md 4.11 to 4.15). Every change is one request
 * to the Mac; a note change is followed by a fresh notes read so the meter follows, and a
 * project change tells the drawer to read its projects again ([ProjectEffect.ProjectsChanged]).
 *
 * A notes read that answers the contract's 404 for an unknown project means the project was
 * deleted elsewhere, so the screen leaves ([ProjectEffect.Gone]); a bare 404 is a Mac older than
 * notes, which shows as a quiet notice rather than an error. Only a Mac that answered can say a
 * project is gone: an unpaired phone or an unreachable Mac says so and stays, with Retry.
 *
 * @property projectId the project this screen shows.
 * @property projectsClient the Mac's project and notes REST surface.
 * @property chatsClient the Mac's chat list, for the project's chats.
 */
class ProjectViewModel(
    private val projectId: String,
    private val projectsClient: ProjectsRestClient,
    private val chatsClient: ChatsClient,
) : ViewModel() {
    private val _state = MutableStateFlow(ProjectUiState())
    val state: StateFlow<ProjectUiState> = _state.asStateFlow()

    private val _effects = Channel<ProjectEffect>(Channel.BUFFERED)

    /** One-shot effects for navigation, each delivered once. */
    val effects: Flow<ProjectEffect> = _effects.receiveAsFlow()

    fun onIntent(intent: ProjectIntent) {
        when (intent) {
            ProjectIntent.Load -> load()
            is ProjectIntent.Rename -> rename(intent.name)
            is ProjectIntent.SetInstructions ->
                change { projectsClient.setInstructions(projectId, intent.text.trim().ifEmpty { null }) }
            ProjectIntent.Delete ->
                launchCatching {
                    projectsClient.delete(projectId)
                    _effects.send(ProjectEffect.Gone(projectId))
                }
            is ProjectIntent.StartEditNote -> startEdit(intent.noteId)
            is ProjectIntent.EditDraftChanged ->
                _state.update { it.copy(noteEdit = it.noteEdit?.copy(draft = intent.text, error = null)) }
            ProjectIntent.SaveNote -> saveNote()
            ProjectIntent.CancelEditNote -> _state.update { it.copy(noteEdit = null) }
            is ProjectIntent.DeleteNote ->
                launchCatching {
                    projectsClient.deleteNote(intent.noteId)
                    readNotes()
                }
            ProjectIntent.NewChat -> launchCatching { _effects.send(ProjectEffect.NewChat(projectId)) }
            is ProjectIntent.OpenChat ->
                launchCatching { _effects.send(ProjectEffect.OpenChat(intent.chatId, projectId)) }
        }
    }

    private fun load() {
        _state.update { it.copy(loading = true, loadFailed = false, error = null) }
        viewModelScope.launch {
            runCatching { read() }.onFailure { failure ->
                if (failure is CancellationException) throw failure
                if (failure is RestHttpException && failure.isUnknownProject) {
                    _effects.trySend(ProjectEffect.Gone(projectId))
                    return@onFailure
                }
                _state.update { it.copy(loading = false, loadFailed = true, error = projectLoadFailure(failure)) }
            }
        }
    }

    private suspend fun read() {
        // The Mac answered that it has no such project: deleted elsewhere since the drawer listed
        // it. An unpaired phone or an unreachable Mac throws instead, so it never lands here.
        val project = projectsClient.find(projectId)
        if (project == null) {
            _effects.send(ProjectEffect.Gone(projectId))
            return
        }
        // One read of this project's chats (the Mac filters by project_id), hidden chats too:
        // the list shows only the listed ones, while the delete dialog counts every chat the
        // cascade would remove.
        val inProject = chatsClient.listInProject(projectId, HiddenFilter.ANY)
        val chats = inProject.filterNot { it.hidden }.sortedByDescending { it.lastActivityAt }
        _state.update {
            it.copy(
                project = project,
                chats = chats,
                chatsDeletedWithIt = inProject.size,
                loading = false,
                error = null,
            )
        }
        readNotes()
    }

    /** Read the notes into the state, telling an unknown project from an older Mac. */
    private suspend fun readNotes() {
        val view: NotesView =
            try {
                projectsClient.notes(projectId)
            } catch (failure: RestHttpException) {
                if (failure.isUnknownProject) {
                    _effects.send(ProjectEffect.Gone(projectId))
                } else if (failure.isNotFound) {
                    _state.update {
                        it.copy(notesNotice = OLDER_MAC_NOTICE, notesLoaded = false, noteGroups = emptyList())
                    }
                } else {
                    throw failure
                }
                return
            }
        _state.update {
            it.copy(
                noteGroups = groupNotes(view.notes),
                tokensUsed = view.tokensUsed,
                tokenCap = effectiveCap(view.tokenCap),
                notesLoaded = true,
                notesNotice = null,
                error = null,
            )
        }
    }

    private fun rename(name: String) {
        val trimmed = name.trim()
        when {
            trimmed.isEmpty() -> _state.update { it.copy(error = "A project needs a name.") }
            trimmed.length > PROJECT_NAME_LIMIT ->
                _state.update { it.copy(error = "A project name can be at most $PROJECT_NAME_LIMIT characters.") }
            isReservedProjectName(trimmed) -> _state.update { it.copy(error = PROJECT_NAME_RESERVED) }
            else -> change { projectsClient.rename(projectId, trimmed) }
        }
    }

    /** Make one project change, show the project the Mac returned, and tell the drawer. */
    private fun change(call: suspend () -> ProjectInfo) {
        launchCatching {
            val project = call()
            _state.update { it.copy(project = project, error = null) }
            _effects.send(ProjectEffect.ProjectsChanged)
        }
    }

    private fun startEdit(noteId: String) {
        val note = _state.value.noteGroups.flatMap { it.notes }.firstOrNull { it.id == noteId } ?: return
        _state.update { it.copy(noteEdit = NoteEdit(noteId, note.content)) }
    }

    /**
     * Save the dialog's text as the Mac stores it. A blank or over-long note is refused here,
     * with the reason in the dialog; a failed save keeps the dialog and the owner's text open.
     */
    private fun saveNote() {
        val edit = _state.value.noteEdit?.takeUnless { it.saving } ?: return
        noteDraftProblem(edit.draft)?.let { problem ->
            _state.update { it.copy(noteEdit = edit.copy(error = problem)) }
            return
        }
        _state.update { it.copy(noteEdit = edit.copy(saving = true, error = null)) }
        viewModelScope.launch {
            runCatching { projectsClient.editNote(edit.noteId, normalizedNote(edit.draft)) }
                .onSuccess {
                    _state.update { it.copy(noteEdit = null) }
                    runCatching { readNotes() }.onFailure(::surface)
                }.onFailure { failure ->
                    if (failure is CancellationException) throw failure
                    _state.update {
                        it.copy(noteEdit = it.noteEdit?.copy(saving = false, error = failure.message ?: SAVE_FAILED))
                    }
                }
        }
    }

    private fun launchCatching(block: suspend () -> Unit) {
        viewModelScope.launch { runCatching { block() }.onFailure(::surface) }
    }

    /**
     * Show a failure. The contract's 404 for an unknown project, from any project call (a
     * rename, the instructions, a delete), means the project was deleted elsewhere while the
     * screen was open, so the screen leaves just as a notes read would make it.
     */
    private fun surface(failure: Throwable) {
        if (failure is CancellationException) throw failure
        if (failure is RestHttpException && failure.isUnknownProject) {
            _effects.trySend(ProjectEffect.Gone(projectId))
            return
        }
        _state.update { it.copy(loading = false, error = failure.message ?: LOAD_FAILED) }
    }

    companion object {
        private const val LOAD_FAILED = "Could not reach your Mac."
        private const val SAVE_FAILED = "The note could not be saved."

        /** The navigation argument that names the project. */
        const val PROJECT_ID_ARG: String = "projectId"

        /** A factory that reaches the paired Mac over the in-process sidecar. */
        fun factory(context: Context): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    val handle: SavedStateHandle = createSavedStateHandle()
                    val store = MacPeerStore.forContext(context)
                    val socketPath = SidecarHost.socketPath(context)
                    val dataLinkEvents = LinkEventCollapser.dataPlane(context)
                    ProjectViewModel(
                        projectId = checkNotNull(handle[PROJECT_ID_ARG]) { "the project screen needs a project id" },
                        projectsClient = PairingAwareProjectsRestClient(socketPath, store::load, dataLinkEvents),
                        chatsClient = PairingAwareChatsClient(socketPath, store::load, dataLinkEvents),
                    )
                }
            }
    }
}

/**
 * What a failed read of the project says, told apart by the failure's type: no Mac, a Mac that
 * refused ([RestHttpException], from any read, the paged listings included, in its own words),
 * or a Mac that could not be reached (a transport fault, a tunnel that would not open, a reply
 * with no status).
 *
 * Arguments:
 *     failure: Why the read failed.
 *
 * Returns: The sentence the screen shows above Retry.
 */
private fun projectLoadFailure(failure: Throwable): String =
    when (failure) {
        is MacNotPairedException -> PROJECT_NOT_PAIRED
        is RestHttpException -> failure.message ?: PROJECT_UNREACHABLE
        else -> PROJECT_UNREACHABLE
    }
