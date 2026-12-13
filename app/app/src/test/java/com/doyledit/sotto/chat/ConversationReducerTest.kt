// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.LinkStatus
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
    fun toggleThinkFlipsOnlyWhenTheMacCanBeReached() {
        val on = reduceToggleThink(ConversationUiState())
        assertTrue(on.thinkNext)
        assertFalse(reduceToggleThink(on).thinkNext)

        val offline = ConversationUiState(linkStatus = LinkStatus.Offline)
        assertFalse(reduceToggleThink(offline).thinkNext)
    }

    @Test
    fun theLinkGoingOfflineClearsTheToggle() {
        val armed = ConversationUiState(thinkNext = true)
        assertFalse(reduceLinkStatus(armed, LinkStatus.Offline).thinkNext)
        assertTrue(reduceLinkStatus(armed, LinkStatus.Connecting).thinkNext)
    }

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

    @Test
    fun failedMarksTheTurnSoItsHeaderCanSettleToDidNotFinish() {
        val error = StreamEvent.Failed("model backend disconnected", "model_backend_unavailable")
        val failed = reduceStreamEvent(streamingStart, error)
        assertTrue(failed.messages.last().failed)
        assertFalse(reduceStreamEvent(streamingStart, StreamEvent.Done).messages.last().failed)
    }

    private fun activity(
        id: String,
        state: ActivityState = ActivityState.Running,
        label: String = "Searching the web",
    ) = ActivityItem(id, ActivityKind.Tool, state, label)

    private fun served(label: String) = ActivityItem.served(label)

    @Test
    fun activityEventAppendsToTheStreamingTurn() {
        val item = activity("tool_0_0")
        val after = reduceStreamEvent(streamingStart, StreamEvent.Activity(item))
        assertEquals(listOf(item), after.messages.last().activity)
    }

    @Test
    fun aSecondEventWithTheSameIdReplacesInPlace() {
        val running = reduceStreamEvent(streamingStart, StreamEvent.Activity(activity("tool_0_0")))
        val done = activity("tool_0_0", ActivityState.Done)
        val after = reduceStreamEvent(running, StreamEvent.Activity(done))
        assertEquals(listOf(done), after.messages.last().activity)
    }

    @Test
    fun firstSeenOrderIsKeptAcrossReplacements() {
        var state = reduceStreamEvent(streamingStart, StreamEvent.Activity(activity("a")))
        state = reduceStreamEvent(state, StreamEvent.Activity(activity("b")))
        state = reduceStreamEvent(state, StreamEvent.Activity(activity("a", ActivityState.Done)))
        assertEquals(listOf("a", "b"), state.messages.last().activity.map { it.id })
        assertEquals(ActivityState.Done, state.messages.last().activity.first().state)
    }

    @Test
    fun servedArrivingFirstStaysLastAcrossLaterSteps() {
        var state = reduceStreamEvent(streamingStart, StreamEvent.ServedBy("test-model:1b"))
        state = reduceStreamEvent(state, StreamEvent.Activity(activity("tool0")))
        state = reduceStreamEvent(state, StreamEvent.Activity(activity("tool1")))
        state = reduceStreamEvent(state, StreamEvent.Activity(activity("tool0", ActivityState.Done)))
        assertEquals(listOf("tool0", "tool1", ActivityItem.SERVED_ID), state.messages.last().activity.map { it.id })
        assertEquals(ActivityState.Done, state.messages.last().activity.first().state)
    }

    @Test
    fun servedArrivingAfterStepsEndsLast() {
        var state = reduceStreamEvent(streamingStart, StreamEvent.Activity(activity("tool0")))
        state = reduceStreamEvent(state, StreamEvent.Activity(activity("tool1")))
        state = reduceStreamEvent(state, StreamEvent.ServedBy("test-model:1b"))
        state = reduceStreamEvent(state, StreamEvent.ServedBy("other:2b"))
        assertEquals(listOf("tool0", "tool1", ActivityItem.SERVED_ID), state.messages.last().activity.map { it.id })
        assertEquals(ActivityItem.macServedLabel("other:2b"), state.messages.last().activity.last().label)
    }

    @Test
    fun activityDoesNotTouchReplyContent() {
        val streamed = reduceStreamEvent(streamingStart, StreamEvent.Delta("Hello"))
        val after = reduceStreamEvent(streamed, StreamEvent.Activity(activity("a")))
        assertEquals("Hello", after.messages.last().content)
        assertTrue(after.messages.last().isStreaming)
        assertEquals("Say hello", after.messages.first().content)
    }

    @Test
    fun servedByAddsTheServedItemWithTheModelTag() {
        val after = reduceStreamEvent(streamingStart, StreamEvent.ServedBy("test-model:1b"))
        assertEquals(listOf(served(ActivityItem.macServedLabel("test-model:1b"))), after.messages.last().activity)
    }

    @Test
    fun servedLocallyAddsTheOfflineReasonAsTheServedLine() {
        val after = reduceStreamEvent(streamingStart, StreamEvent.ServedLocally)
        assertEquals(listOf(served(ActivityItem.OFFLINE_SERVED_LABEL)), after.messages.last().activity)
        assertTrue(after.messages.last().servedOnDevice)
    }

    @Test
    fun phoneAnswerAfterFailedMacAttemptKeepsOnlyTheLocalServedItem() {
        var state = reduceStreamEvent(streamingStart, StreamEvent.Activity(activity("tool_0_0")))
        state = reduceStreamEvent(state, StreamEvent.ServedBy("test-model:1b"))
        state = reduceStreamEvent(state, StreamEvent.ServedLocally)
        assertEquals(listOf(served(ActivityItem.OFFLINE_SERVED_LABEL)), state.messages.last().activity)
    }

    @Test
    fun activityOnANonStreamingMessageIsIgnored() {
        val settled =
            ConversationUiState(messages = listOf(ChatMessage(Role.User, "Hi"), ChatMessage(Role.Assistant, "Hello")))
        assertEquals(settled, reduceStreamEvent(settled, StreamEvent.Activity(activity("a"))))
        assertEquals(settled, reduceStreamEvent(settled, StreamEvent.ServedBy("test-model:1b")))
        val empty = ConversationUiState()
        assertEquals(empty, reduceStreamEvent(empty, StreamEvent.Activity(activity("a"))))
    }
}
