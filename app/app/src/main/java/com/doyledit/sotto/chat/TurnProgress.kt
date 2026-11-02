// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import android.util.Log

/**
 * What one streamed turn has done so far, observed event by event by [ConversationViewModel]:
 * whether the Mac finished it, whether the phone answered it, whether its chat turned out to
 * be gone, plus the timing log lines. It answers the one question asked once the turn ends:
 * does the drawer need to read the chat list again.
 *
 * @property startedBound whether the conversation was bound to a chat when the turn started.
 */
internal class TurnProgress(private val startedBound: Boolean) {
    /** True once the stream's `[DONE]` arrived. */
    var sawDone = false
        private set

    private var servedLocally = false
    private var chatGone = false
    private var firstToken = true
    private val startNs = System.nanoTime()

    init {
        Log.i(TIMING_TAG, "turn sent")
    }

    /** Fold one event of the turn into what it has done. */
    fun observe(event: StreamEvent) {
        when (event) {
            is StreamEvent.Delta ->
                if (firstToken) {
                    firstToken = false
                    Log.i(TIMING_TAG, "first token @${elapsedMs()}ms")
                }
            StreamEvent.Done -> {
                sawDone = true
                Log.i(TIMING_TAG, "stream done @${elapsedMs()}ms")
            }
            StreamEvent.ServedLocally -> servedLocally = true
            is StreamEvent.Failed -> chatGone = chatGone || event.code == TunnelingChatCompletionsClient.CHAT_GONE
            else -> Unit
        }
    }

    /**
     * Whether the drawer should read the chat list again now that the turn is over. A turn
     * the Mac finished may have created and titled a chat (#396); a turn that moved the
     * conversation onto a new chat did create one, even if it then failed or the phone
     * answered it (#444); and a gone chat should drop out of the list. A turn the phone
     * answered with nothing from the Mac changed nothing there.
     *
     * @param boundNow whether the conversation is bound to a chat now.
     * @return true when the list may have changed.
     */
    fun changedChats(boundNow: Boolean): Boolean {
        val finishedOnTheMac = sawDone && !servedLocally
        val boundANewChat = !startedBound && boundNow
        return finishedOnTheMac || boundANewChat || chatGone
    }

    private fun elapsedMs(): Long = (System.nanoTime() - startNs) / NANOS_PER_MILLI

    private companion object {
        const val TIMING_TAG = "SottoTiming"
        const val NANOS_PER_MILLI = 1_000_000
    }
}
