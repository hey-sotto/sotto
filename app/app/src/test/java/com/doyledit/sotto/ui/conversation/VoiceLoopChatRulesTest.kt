// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.CHAT_GONE_NOTICE
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.transport.LinkStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The voice loop's rules for the conversation's chat (issue #444), shared by in-app voice mode
 * and the wake overlay: the mic stays closed while an opened chat loads (and reopens by itself
 * when it has), push-to-talk cannot start then either, a turn the conversation refuses is said
 * out loud instead of stranding the loop in Thinking, and a chat gone from the Mac is spoken.
 */
class VoiceLoopChatRulesTest {
    @Test
    fun handsFreeListensOnlyWhenNothingHoldsTheMic() {
        assertTrue(mayListen(muted = false, showSettings = false, phase = VoicePhase.Listening, chatLoading = false))
        assertFalse(mayListen(muted = true, showSettings = false, phase = VoicePhase.Listening, chatLoading = false))
        assertFalse(mayListen(muted = false, showSettings = true, phase = VoicePhase.Listening, chatLoading = false))
        assertFalse(mayListen(muted = false, showSettings = false, phase = VoicePhase.Thinking, chatLoading = false))
    }

    @Test
    fun theMicStaysClosedWhileAnOpenedChatLoads() {
        // Nothing spoken in the gap could be sent: the chat's own history is not there yet.
        assertFalse(mayListen(muted = false, showSettings = false, phase = VoicePhase.Listening, chatLoading = true))
    }

    @Test
    fun pushToTalkCannotStartWhileAnOpenedChatLoads() {
        fun hold(
            phase: VoicePhase = VoicePhase.Idle,
            handsFree: Boolean = false,
            confirming: Boolean = false,
            chatLoading: Boolean = false,
        ) = mayHoldToTalk(handsFree, confirming, phase, chatLoading)

        assertTrue(hold())
        assertTrue(hold(phase = VoicePhase.Speaking))
        assertFalse(hold(chatLoading = true))
        assertFalse(hold(handsFree = true))
        assertFalse(hold(confirming = true))
        assertFalse(hold(phase = VoicePhase.Thinking))
    }

    @Test
    fun aTurnTheConversationAcceptsHasNoRefusal() {
        assertNull(refusedSpokenTurn(ConversationUiState(input = "Text Mom", linkStatus = LinkStatus.Online)))
    }

    @Test
    fun aTurnRefusedWhileAChatLoadsSaysSo() {
        val loading = ConversationUiState(input = "Text Mom", selectedChatId = "c-7", loadingChatId = "c-7")

        assertEquals(SPOKEN_CHAT_LOADING, refusedSpokenTurn(loading))
    }

    @Test
    fun aTurnRefusedOfflineSaysSo() {
        val offline = ConversationUiState(input = "Text Mom", linkStatus = LinkStatus.Offline)

        assertEquals(SPOKEN_MAC_UNREACHABLE, refusedSpokenTurn(offline))
    }

    @Test
    fun anyOtherRefusalStillSaysSomething() {
        assertNotNull(refusedSpokenTurn(ConversationUiState(input = "Text Mom", isStreaming = true)))
    }

    @Test
    fun aChatGoneFromTheMacIsSpoken() {
        assertEquals(
            "That chat is gone from your Mac. Say it again to start a new one.",
            spokenFailure(CHAT_GONE_NOTICE),
        )
    }

    @Test
    fun otherFailuresStaySilentAsBefore() {
        assertNull(spokenFailure("the server returned HTTP 500"))
        assertNull(spokenFailure(null))
    }
}
