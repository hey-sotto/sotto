// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [reduceStreamEvent], the pure fold of stream events onto the
 * conversation state. These cover the incremental-append and turn-close guarantees
 * of docs/specs/api.md section 8 without any coroutine machinery.
 */
class ConversationReducerTest {
    private val streamingStart =
        ConversationUiState(
            messages =
                listOf(
                    ChatMessage(Role.User, "Say hello"),
                    ChatMessage(Role.Assistant, "", isStreaming = true),
                ),
            isStreaming = true,
        )

    @Test
    fun roleStartedLeavesStateUnchanged() {
        assertEquals(streamingStart, reduceStreamEvent(streamingStart, StreamEvent.RoleStarted))
    }

    @Test
    fun deltaAppendsToTheStreamingTurn() {
        val afterFirst = reduceStreamEvent(streamingStart, StreamEvent.Delta("Hello"))
        val afterSecond = reduceStreamEvent(afterFirst, StreamEvent.Delta(" there"))
        assertEquals("Hello there", afterSecond.messages.last().content)
        assertTrue("turn still streaming", afterSecond.messages.last().isStreaming)
        assertTrue("state still streaming", afterSecond.isStreaming)
    }

    @Test
    fun deltaNeverTouchesTheUserTurn() {
        val after = reduceStreamEvent(streamingStart, StreamEvent.Delta("Hi"))
        assertEquals("Say hello", after.messages.first().content)
    }

    @Test
    fun completedFinalizesTheTurn() {
        val streamed = reduceStreamEvent(streamingStart, StreamEvent.Delta("Hello there friend"))
        val done = reduceStreamEvent(streamed, StreamEvent.Completed("stop"))
        assertFalse(done.isStreaming)
        assertFalse(done.messages.last().isStreaming)
        assertEquals("Hello there friend", done.messages.last().content)
        assertNull(done.error)
    }

    @Test
    fun doneFinalizesTheTurn() {
        val done = reduceStreamEvent(streamingStart, StreamEvent.Done)
        assertFalse(done.isStreaming)
        assertFalse(done.messages.last().isStreaming)
    }

    @Test
    fun failedKeepsPartialContentAndSetsError() {
        val partial = reduceStreamEvent(streamingStart, StreamEvent.Delta("Let me check"))
        val error = StreamEvent.Failed("model backend disconnected", "model_backend_unavailable")
        val failed = reduceStreamEvent(partial, error)
        assertFalse(failed.isStreaming)
        assertFalse(failed.messages.last().isStreaming)
        assertEquals("Let me check", failed.messages.last().content)
        assertEquals("model backend disconnected", failed.error)
    }
}
