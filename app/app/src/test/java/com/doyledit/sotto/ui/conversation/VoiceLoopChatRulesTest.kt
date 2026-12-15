// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.CHAT_GONE_NOTICE
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.chat.PROJECT_GONE_NOTICE
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.voice.VoiceInputMode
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
    fun aProjectGoneFromTheMacIsSpoken() {
        assertEquals(
            "That project is gone from your Mac. Say it again to start a new chat.",
            spokenFailure(PROJECT_GONE_NOTICE),
        )
    }

    @Test
    fun otherFailuresStaySilentAsBefore() {
        assertNull(spokenFailure("the server returned HTTP 500"))
        assertNull(spokenFailure(null))
    }

    private fun followUp(
        reply: String = "Which Mom, mobile or home?",
        heardAReply: Boolean = true,
        showSettings: Boolean = false,
        confirming: Boolean = false,
        chatLoading: Boolean = false,
    ) = reopensForFollowUp(reply, handsFree = false, heardAReply, showSettings, confirming, chatLoading, popup = false)

    @Test
    fun aPushToTalkReplyThatAsksSomethingReopensTheMicOnce() {
        assertTrue(followUp())
        assertFalse(followUp(reply = "Sent."))
        // Hands-free reopens through its own listen effect, never as a follow-up.
        assertFalse(
            reopensForFollowUp(
                "Which Mom, mobile or home?",
                handsFree = true,
                heardAReply = true,
                showSettings = false,
                confirming = false,
                chatLoading = false,
                popup = false,
            ),
        )
    }

    private fun popupFollowUp(
        reply: String = "Sent.",
        heardAReply: Boolean = true,
        showSettings: Boolean = false,
        confirming: Boolean = false,
        chatLoading: Boolean = false,
    ) = reopensForFollowUp(reply, handsFree = false, heardAReply, showSettings, confirming, chatLoading, popup = true)

    @Test
    fun aPopupReopensTheMicAfterEveryReplyInPushToTalk() {
        assertTrue(popupFollowUp(reply = "Which Mom, mobile or home?"))
        assertTrue(popupFollowUp(reply = "Okay."))
        assertFalse(popupFollowUp(heardAReply = false))
        assertFalse(popupFollowUp(showSettings = true))
        assertFalse(popupFollowUp(confirming = true))
        assertFalse(popupFollowUp(chatLoading = true))
    }

    @Test
    fun thePopupButtonIsATapAndEverythingElseKeepsTheInputMode() {
        assertTrue(tapsToTalk(popup = true, handsFree = false))
        assertFalse(tapsToTalk(popup = true, handsFree = true))
        assertFalse(tapsToTalk(popup = false, handsFree = false))
        assertFalse(tapsToTalk(popup = false, handsFree = true))
    }

    @Test
    fun aTapToTalkButtonIsNeverCalledHold() {
        val popupUi = VoiceModeUi(VoicePhase.Idle, VoiceInputMode.PUSH_TO_TALK, 0f, "", false, tapToTalk = true)
        assertEquals("Tap to talk", caption(popupUi))
        assertEquals("Tap to talk", spokenCaption(popupUi))
    }

    @Test
    fun aRefusalLineAfterAReplyThatAskedSomethingDoesNotReopenTheMic() {
        // "Which Mom?" was heard minutes ago; "I can't reach your Mac right now." was the last
        // thing said, and it asked nothing.
        assertFalse(followUp(reply = "Which Mom, mobile or home?", heardAReply = false))
    }

    @Test
    fun aFollowUpObeysThePushToTalkRule() {
        assertFalse(followUp(chatLoading = true))
        assertFalse(followUp(confirming = true))
        assertFalse(followUp(showSettings = true))
    }

    private fun ui(
        phase: VoicePhase,
        mode: VoiceInputMode = VoiceInputMode.PUSH_TO_TALK,
        loadingChat: Boolean = true,
    ) = VoiceModeUi(phase, mode, level = 0f, partial = "", muted = false, loadingChat = loadingChat)

    @Test
    fun whileAChatLoadsTheCaptionSaysSo() {
        assertEquals("Loading chat", caption(ui(VoicePhase.Idle)))
        assertEquals("Loading chat", caption(ui(VoicePhase.Listening, VoiceInputMode.HANDS_FREE)))
        assertEquals("Loading chat", spokenCaption(ui(VoicePhase.Idle)))
        // A line being spoken still reads as speaking.
        assertEquals("Speaking…", caption(ui(VoicePhase.Speaking)))
    }

    @Test
    fun aPushToTalkHoldDuringALoadIsNotIgnoredSilently() {
        // The hold opens no mic (mayHoldToTalk), but the caption it is pressed under already
        // says why.
        assertFalse(mayHoldToTalk(handsFree = false, confirming = false, phase = VoicePhase.Idle, chatLoading = true))
        assertEquals("Loading chat", caption(ui(VoicePhase.Idle)))
        assertEquals("Hold to talk", caption(ui(VoicePhase.Idle, loadingChat = false)))
    }

    @Test
    fun anOnlineSendNeverAsksTheFastPath() =
        kotlinx.coroutines.test.runTest {
            var asked = 0
            val online = ConversationUiState(input = "Set a timer", linkStatus = LinkStatus.Online)

            assertNull(refusalUnlessQuick(online) { asked++ > -1 })
            assertEquals(0, asked)
        }

    @Test
    fun aRefusedSendIsLiftedWhenTheFastPathTakesIt() =
        kotlinx.coroutines.test.runTest {
            val offline = ConversationUiState(input = "Set a timer", linkStatus = LinkStatus.Offline)

            assertNull(refusalUnlessQuick(offline) { true })
            assertEquals(SPOKEN_MAC_UNREACHABLE, refusalUnlessQuick(offline) { false })
        }
}
