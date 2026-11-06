// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.MacNotPairedException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/** One change the drawer makes on the Mac, with what the conversation says when it fails. */
enum class ChatChange(val failure: String) {
    PIN("Could not pin that chat on your Mac."),
    UNPIN("Could not unpin that chat on your Mac."),
    KEEP("Could not keep that voice command on your Mac."),
    MOVE("Could not move that chat on your Mac."),
    SHARE("Could not share that chat on your Mac."),
    MAKE_PRIVATE("Could not make that chat private on your Mac."),
    RENAME("Could not rename that chat on your Mac."),
    DELETE("Could not delete that chat on your Mac."),
    CREATE_PROJECT("Could not create that project on your Mac."),
}

/**
 * The drawer's failed actions (pin, keep, move, share, rename, delete, a new project), kept apart
 * from a failed turn: the failure shows as [ConversationUiState.actionError] with its own message,
 * and its Retry runs that action again, never an earlier turn. A failed turn keeps its own error
 * and its own Retry.
 *
 * Only the latest failure is kept. It ends when it is retried or dismissed, or when the same
 * action on the same thing later succeeds (the owner redid it from the menu).
 *
 * Arguments:
 *     state: The ViewModel's state holder.
 */
internal class ChatActionFailures(private val state: MutableStateFlow<ConversationUiState>) {
    private data class Pending(val change: ChatChange, val target: String, val again: () -> Unit)

    private var pending: Pending? = null

    /**
     * Record a failed action.
     *
     * Arguments:
     *     failure: Why it failed; a cancellation is rethrown, never recorded.
     *     change: Which action it was.
     *     target: The chat or project name it was for.
     *     again: Runs the action again.
     *     message: What to say, when it is not the action's own sentence. A phone with no Mac
     *         paired says that instead ([MacNotPairedException]), never that the Mac refused.
     */
    fun failed(
        failure: Throwable?,
        change: ChatChange,
        target: String,
        again: () -> Unit,
        message: String = change.failure,
    ) {
        if (failure is CancellationException) throw failure
        pending = Pending(change, target, again)
        val shown = (failure as? MacNotPairedException)?.message ?: message
        state.update { it.copy(actionError = shown) }
    }

    /** The action [change] on [target] worked: a failure recorded for it is over. */
    fun succeeded(
        change: ChatChange,
        target: String,
    ) {
        val current = pending ?: return
        if (current.change == change && current.target == target) clear()
    }

    /** Retry or dismiss the failure, as the owner chose on its banner. */
    fun onIntent(intent: ConversationIntent.ActionBanner) {
        when (intent) {
            ConversationIntent.RetryAction -> retry()
            ConversationIntent.DismissActionError -> clear()
        }
    }

    /** Run the failed action again (its failure banner closes until it fails again). */
    private fun retry() {
        val again = pending?.again ?: return
        clear()
        again()
    }

    private fun clear() {
        pending = null
        state.update { it.copy(actionError = null) }
    }
}
