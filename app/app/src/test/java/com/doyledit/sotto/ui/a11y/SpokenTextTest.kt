// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.a11y

import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.transport.LinkStatus
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The words TalkBack actually says. These are the whole screen for a user who cannot see it,
 * so each phrasing is pinned rather than left to whatever the visual layout happens to
 * concatenate: an unattributed transcript, a bare "26B", or a code read as a number are all
 * silent failures on a sighted review.
 */
class SpokenTextTest {
    @Test
    fun aUserTurnIsAttributedToTheUser() {
        assertEquals("You said: remind me at six", SpokenText.userTurn("remind me at six"))
    }

    @Test
    fun theThinkingPlaceholderSpeaksOneStablePhrase() {
        // The visible word is picked at random per turn for whimsy; the spoken one must not be,
        // or the same state reads as a different thing every turn.
        assertEquals("Sotto is thinking", SpokenText.THINKING)
    }

    @Test
    fun everyLinkStateHasItsOwnPhrase() {
        assertEquals("Connected to your Mac", SpokenText.linkStatus(LinkStatus.Online))
        assertEquals("Connecting to your Mac", SpokenText.linkStatus(LinkStatus.Connecting))
        assertEquals("Offline, reconnecting to your Mac", SpokenText.linkStatus(LinkStatus.Offline))
    }

    @Test
    fun theDictationTranscriptAnnouncesTheWordsSoFar() {
        assertEquals("Listening", SpokenText.transcript(partialText = "", error = null))
        assertEquals("Heard: set a timer", SpokenText.transcript(partialText = "set a timer", error = null))
    }

    @Test
    fun aDictationErrorReplacesTheTranscript() {
        assertEquals(
            "Dictation failed: no microphone",
            SpokenText.transcript(partialText = "set a timer", error = "no microphone"),
        )
    }

    @Test
    fun aToolIsNamedWithItsRiskTierAndOnlyAHighOneIsSensitive() {
        assertEquals("Send SMS, high risk, sensitive", SpokenText.tool("Send SMS", Risk.HIGH))
        assertEquals("Read clipboard, medium risk", SpokenText.tool("Read clipboard", Risk.MEDIUM))
        assertEquals("Set a timer, low risk", SpokenText.tool("Set a timer", Risk.LOW))
    }

    @Test
    fun theModelBadgeSaysWhatTheNumberIs() {
        assertEquals("Model, 26B", SpokenText.modelBadge("26B"))
    }

    @Test
    fun aPairingCodeIsSpelledOutDigitByDigit() {
        // Matching the Mac's SASFormat.spelledOut: "472916" must be heard as six digits to
        // compare against the Mac, not as "four hundred seventy-two thousand...".
        assertEquals("4 7 2 9 1 6", SpokenText.spelledOut("472916"))
        assertEquals("4 7 2 9 1 6", SpokenText.spelledOut("472 916"))
        assertEquals("", SpokenText.spelledOut(""))
    }

    @Test
    fun theVoiceCommandsRowSaysItsCount() {
        assertEquals("Voice commands, no chats", SpokenText.voiceCommands(0))
        assertEquals("Voice commands, 1 chat", SpokenText.voiceCommands(1))
        assertEquals("Voice commands, 4 chats", SpokenText.voiceCommands(4))
    }

    @Test
    fun aProjectHeaderSaysItsNameAndCount() {
        assertEquals("Project Work, 2 chats", SpokenText.projectGroup("Work", 2))
        assertEquals("Project Home, 1 chat", SpokenText.projectGroup("Home", 1))
    }

    @Test
    fun expansionIsAStateOfItsOwn() {
        assertEquals("Expanded", SpokenText.expansion(true))
        assertEquals("Collapsed", SpokenText.expansion(false))
    }
}
