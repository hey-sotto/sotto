// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.transport.LinkStatus

/**
 * The immutable UI state for the conversation screen (the single source of truth the
 * ViewModel exposes as a `StateFlow`, per the MVI convention in CLAUDE.md).
 *
 * [messages] is the rendered transcript of the selected project, oldest first, with
 * the in-flight assistant turn last while [isStreaming] is true. [input] is the draft
 * in the composer. [error] holds a human-readable message when the last turn or a
 * load failed, and is cleared when the next turn or selection starts.
 *
 * [projects] backs the selector, most recent first. [selectedProjectId] names the
 * active project, with `null` meaning the project-less "Recent" bucket. [histories]
 * caches each bucket's transcript keyed by that same nullable id, so switching between
 * projects restores the prior conversation instead of refetching it. [messages] is
 * always the transcript of the selected bucket.
 *
 * [linkStatus] mirrors the iroh link to the Mac. Sending is blocked only once the link
 * is confirmed [LinkStatus.Offline]; a still-[LinkStatus.Connecting] link is treated
 * optimistically so the first turn is not gated on the sidecar's first event.
 *
 * [edgeFallbackReady] is true when the phone's own model can answer a turn. Offline gating
 * exists because a turn the Mac cannot answer is a dead turn, so once the phone can answer
 * it itself the composer stays live.
 *
 * [selectedChatId] and [selectedChatProjectId] are the chat on the Mac this conversation is
 * bound to ([binding]), sent with every turn so the conversation stays in one chat (issue
 * #444). Opening a chat from the drawer binds it; a new conversation starts unbound and
 * adopts the ids the Mac echoes on its first turn ([StreamEvent.Routed]). A new chat started
 * inside a project has a [selectedChatProjectId] and no [selectedChatId] until that echo. [loadingChatId]
 * names a chat opened from the drawer whose transcript has not loaded yet: sending is blocked
 * until it has, so a turn never reaches a chat without that chat's own history.
 *
 * [drawerProjects] are the Mac's projects as its REST API lists them (with the default project
 * marked), which the drawer groups chats under and the move picker offers. They are empty until
 * the first read lands, or when it failed, and the drawer then lists every chat under Recents.
 *
 * [thinkNext] is the "Think harder" toggle: the next typed turn asks the model to reason first. It
 * is off by default, resets after every send, is cleared while the link is [LinkStatus.Offline],
 * and is never persisted. Voice turns never use it.
 *
 * [turnsStarted] counts the turns this conversation has started, so a surface that sent one
 * (the voice loop) can tell when the state it reads already reflects that turn.
 *
 * [actionError] says a drawer action (pin, keep, move, share, rename, delete, a new project)
 * failed. It is kept apart from [error], which belongs to the turn: its banner's Retry runs that
 * action again ([ConversationIntent.RetryAction]) and never resends a turn.
 *
 * [notesRemoval] is a Make private or Move waiting on the owner's yes, because the chat is
 * shared and the change removes the notes it wrote from its project.
 */
data class ConversationUiState(
    val messages: List<ChatMessage> = emptyList(),
    val input: String = "",
    val isStreaming: Boolean = false,
    val error: String? = null,
    val projects: List<Project> = emptyList(),
    val selectedProjectId: String? = null,
    val histories: Map<String?, List<ChatMessage>> = emptyMap(),
    val linkStatus: LinkStatus = LinkStatus.Connecting,
    val chats: List<Chat> = emptyList(),
    val selectedChatId: String? = null,
    val selectedChatProjectId: String? = null,
    val loadingChatId: String? = null,
    val turnsStarted: Int = 0,
    val edgeFallbackReady: Boolean = false,
    val drawerProjects: List<ProjectInfo> = emptyList(),
    val actionError: String? = null,
    val notesRemoval: NotesRemoval? = null,
    val thinkNext: Boolean = false,
) {
    /**
     * The chat every turn of this conversation is sent to, or null before its first turn. A new
     * chat started inside a project has no chat yet but names its project, so the first turn
     * creates the chat there.
     */
    val binding: ChatBinding?
        get() =
            if (selectedChatId == null && selectedChatProjectId == null) {
                null
            } else {
                ChatBinding(chatId = selectedChatId, projectId = selectedChatProjectId)
            }

    /**
     * True when there is a non-blank draft, no turn is currently streaming, no opened chat is
     * still loading its transcript, and the turn can reach a model: either the link to the
     * Mac is not known to be down, or the on-device fallback is installed and can answer
     * without it.
     */
    val canSend: Boolean
        get() =
            input.isNotBlank() &&
                !isStreaming &&
                loadingChatId == null &&
                (linkStatus != LinkStatus.Offline || edgeFallbackReady)

    /** True when the toggle can be used: the Mac, which does the thinking, is not known to be down. */
    val canThink: Boolean
        get() = linkStatus != LinkStatus.Offline

    /**
     * True when the error on screen can be retried. A chat or project gone from the Mac cannot:
     * its message is already back in the composer, and sending it again starts a new chat.
     */
    val canRetry: Boolean
        get() = error != null && !isGoneNotice(error)

    /** True once the bucket named by [projectId] has a cached transcript. */
    fun hasHistoryFor(projectId: String?): Boolean = histories.containsKey(projectId)
}

/**
 * A Make private or Move on a shared chat that wrote notes, waiting on the owner's yes: the Mac
 * removes those notes from the project at once (owner-edited ones too), with no undo.
 *
 * @property intent the change to make once the owner says yes.
 * @property projectName the project the notes leave, or null when the phone does not know it.
 * @property noteCount how many notes go, or null when they could not be counted.
 */
data class NotesRemoval(
    val intent: ConversationIntent.Organize,
    val projectName: String?,
    val noteCount: Int?,
) {
    /** The dialog's title: what the change is. */
    val title: String
        get() = if (intent is ConversationIntent.MoveChat) "Move this chat?" else "Make this chat private?"

    /** The dialog's confirm button. */
    val confirmLabel: String
        get() = if (intent is ConversationIntent.MoveChat) "Move" else "Make private"

    /** The dialog's sentence: what leaves the project. */
    val message: String
        get() {
            val notes =
                when (noteCount) {
                    null -> "the notes this chat wrote"
                    1 -> "1 note"
                    else -> "$noteCount notes"
                }
            val project = projectName ?: "its project"
            return "This removes $notes from $project, including any you edited. This cannot be undone."
        }
}

/**
 * Folds a new [LinkStatus] onto the state. Only the link indicator changes; the
 * transcript, the composer draft, and any standing error are left untouched, so a link
 * flap never disturbs what the user is reading or the message they are about to retry.
 *
 * @param state the current state.
 * @param status the link status just reported by the transport.
 * @return the next state.
 */
fun reduceLinkStatus(
    state: ConversationUiState,
    status: LinkStatus,
): ConversationUiState = state.copy(linkStatus = status, thinkNext = state.thinkNext && status != LinkStatus.Offline)

/**
 * Flips the "Think harder" toggle for the next typed turn. Ignored while the Mac is known to be
 * unreachable, since the phone's own model has no thinking mode.
 *
 * @param state the current state.
 * @return the next state.
 */
fun reduceToggleThink(state: ConversationUiState): ConversationUiState =
    if (state.canThink) state.copy(thinkNext = !state.thinkNext) else state

/**
 * Applies one [StreamEvent] to the state, returning the next immutable state.
 *
 * This is the pure core of the streaming turn: it appends [StreamEvent.Delta]
 * fragments to the trailing assistant message as they arrive (so the UI renders
 * token-by-token, not only at end of stream) and finalizes that message on
 * completion or failure.
 *
 * @param state the current state, whose last message is the streaming assistant turn.
 * @param event the decoded stream event to apply.
 * @return the next state.
 */
fun reduceStreamEvent(
    state: ConversationUiState,
    event: StreamEvent,
): ConversationUiState =
    when (event) {
        StreamEvent.RoleStarted -> state
        is StreamEvent.Routed -> state.adoptRouting(event)
        is StreamEvent.ServedBy -> state.upsertActivity(ActivityItem.served(ActivityItem.macServedLabel(event.model)))
        is StreamEvent.Activity -> state.upsertActivity(event.item)
        StreamEvent.ServedLocally -> state.markStreamingTurnLocal()
        is StreamEvent.Delta -> state.appendToStreamingTurn(event.content)
        is StreamEvent.Completed -> state.finalizeStreamingTurn()
        is StreamEvent.Failed ->
            if (event.code == TunnelingChatCompletionsClient.CHAT_GONE) {
                state.chatGone()
            } else {
                state.finalizeStreamingTurn(failed = true).copy(error = event.message)
            }
        StreamEvent.Done -> state.finalizeStreamingTurn()
    }

/**
 * Folds a freshly loaded project list onto the state. Selection, the visible
 * transcript, and cached histories are untouched, so a refresh does not disturb the
 * conversation the user is reading.
 *
 * @param state the current state.
 * @param projects the projects returned by the store, most recent first.
 * @return the next state.
 */
fun reduceProjectsLoaded(
    state: ConversationUiState,
    projects: List<Project>,
): ConversationUiState = state.copy(projects = projects)

/**
 * Switches the active project to [projectId] (`null` for the "Recent" bucket). The
 * current transcript is finalized and stashed under the outgoing project so a later
 * switch back is lossless, then the incoming project's cached transcript becomes the
 * visible one (empty until the ViewModel loads it for a bucket seen for the first
 * time). The composer draft, any in-flight stream, and any error are reset, and the
 * conversation is unbound from any chat: the transcript on screen is now the bucket's, so a
 * send must not append it to the chat that was open (issue #444).
 *
 * @param state the current state.
 * @param projectId the project to select, or `null` for the project-less bucket.
 * @return the next state.
 */
fun reduceProjectSelected(
    state: ConversationUiState,
    projectId: String?,
): ConversationUiState {
    if (projectId == state.selectedProjectId) return state
    val settled = state.finalizeStreamingTurn()
    val stashed = settled.histories + (settled.selectedProjectId to settled.messages)
    return settled.copy(
        selectedProjectId = projectId,
        histories = stashed,
        messages = stashed[projectId].orEmpty(),
        input = "",
        error = null,
        selectedChatId = null,
        selectedChatProjectId = null,
        loadingChatId = null,
    )
}

/**
 * Caches [messages] as the transcript of the bucket named by [projectId] and, when
 * that bucket is the one currently selected and no chat is open, makes it the visible
 * transcript. An open chat's transcript is that chat's own and is never replaced by a
 * bucket's, which a late or repeated workspace load would otherwise do (issue #444).
 *
 * @param state the current state.
 * @param projectId the bucket the transcript belongs to, `null` for "Recent".
 * @param messages the loaded history, oldest first.
 * @return the next state.
 */
fun reduceHistoryLoaded(
    state: ConversationUiState,
    projectId: String?,
    messages: List<ChatMessage>,
): ConversationUiState {
    val cached = state.histories + (projectId to messages)
    return if (state.selectedProjectId == projectId && state.selectedChatId == null) {
        state.copy(histories = cached, messages = messages)
    } else {
        state.copy(histories = cached)
    }
}

/**
 * Binds an unbound conversation to the chat the Mac filed its turn under (issue #444). The
 * ids are adopted as soon as they arrive, before the reply and whether or not it finishes,
 * because the Mac already created the chat and stored the user message. A conversation that
 * is already bound keeps its chat: an echo of the same chat changes nothing, and an echo of
 * another one can only come from a turn the user has since navigated away from.
 */
private fun ConversationUiState.adoptRouting(event: StreamEvent.Routed): ConversationUiState {
    val chatId = event.chatId
    val adoptable = chatId != null && (selectedChatId == null || selectedChatId == chatId)
    return if (adoptable) {
        copy(selectedChatId = chatId, selectedChatProjectId = event.projectId ?: selectedChatProjectId)
    } else {
        this
    }
}

/**
 * The bound chat is gone from the Mac (issue #444): unbind, clear its transcript, and put the
 * message that was not sent back in the composer (unless a newer draft is already there), with
 * a notice saying so. The message is not
 * resent by itself, since that would carry the gone chat's transcript into a new chat.
 *
 * A new chat started inside a project has no chat yet, so the Mac's 404 there means the project
 * is gone: the notice says that instead, and the conversation becomes a plain New chat.
 */
private fun ConversationUiState.chatGone(): ConversationUiState =
    copy(
        selectedChatId = null,
        selectedChatProjectId = null,
        loadingChatId = null,
        messages = emptyList(),
        // A draft typed while the turn ran is the newer intent and is kept.
        input = input.ifBlank { messages.lastOrNull { it.role == Role.User }?.content.orEmpty() },
        isStreaming = false,
        error = if (selectedChatId == null && selectedChatProjectId != null) PROJECT_GONE_NOTICE else CHAT_GONE_NOTICE,
    )

private fun ConversationUiState.appendToStreamingTurn(fragment: String): ConversationUiState {
    val last = messages.lastOrNull()
    if (last == null || !last.isStreaming) return this
    val updated = last.copy(content = last.content + fragment)
    return copy(messages = messages.dropLast(1) + updated)
}

private fun ConversationUiState.finalizeStreamingTurn(failed: Boolean = false): ConversationUiState {
    val last = messages.lastOrNull()
    val finalized =
        if (last != null && last.isStreaming) {
            messages.dropLast(1) + last.copy(isStreaming = false, failed = failed)
        } else {
            messages
        }
    return copy(messages = finalized, isStreaming = false)
}
