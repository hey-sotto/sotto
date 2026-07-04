// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.LinkStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [reduceLinkStatus] and the offline half of [ConversationUiState.canSend].
 * These are the pure `test:ci` assertions for issue #33: an offline link blocks sending,
 * the link coming back restores it, and a status change never disturbs the transcript or
 * a standing error.
 */
class LinkStatusReducerTest {
    @Test
    fun offlineBlocksSendingEvenWithADraft() {
        val ready = ConversationUiState(input = "hi", linkStatus = LinkStatus.Online)
        assertTrue("a draft over a live link can send", ready.canSend)

        val offline = reduceLinkStatus(ready, LinkStatus.Offline)

        assertEquals(LinkStatus.Offline, offline.linkStatus)
        assertFalse("an offline link cannot send", offline.canSend)
    }

    @Test
    fun comingBackOnlineRestoresSending() {
        val offline = ConversationUiState(input = "hi", linkStatus = LinkStatus.Offline)
        assertFalse(offline.canSend)

        val online = reduceLinkStatus(offline, LinkStatus.Online)

        assertEquals(LinkStatus.Online, online.linkStatus)
        assertTrue("the reconnected link can send again", online.canSend)
    }

    @Test
    fun connectingStillAllowsSending() {
        val connecting = ConversationUiState(input = "hi", linkStatus = LinkStatus.Connecting)

        assertTrue("only a confirmed disconnect blocks sending", connecting.canSend)
    }

    @Test
    fun linkStatusChangeLeavesTheTranscriptAndErrorUntouched() {
        val state =
            ConversationUiState(
                messages = listOf(ChatMessage(Role.User, "hi")),
                error = "boom",
                linkStatus = LinkStatus.Online,
            )

        val offline = reduceLinkStatus(state, LinkStatus.Offline)

        assertEquals(state.messages, offline.messages)
        assertEquals("boom", offline.error)
    }
}
