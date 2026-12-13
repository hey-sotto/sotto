// SPDX-License-Identifier: AGPL-3.0-only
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
    fun theVoiceScreenThinkingStateSpeaksOneStablePhrase() {
        assertEquals("sotto is thinking", SpokenText.THINKING)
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
    fun theOpenProjectButtonNamesItsProject() {
        assertEquals("Open project Work", SpokenText.Project.open("Work"))
    }

    @Test
    fun expansionIsAStateOfItsOwn() {
        assertEquals("Expanded", SpokenText.expansion(true))
        assertEquals("Collapsed", SpokenText.expansion(false))
    }

    @Test
    fun thinkHarderIsNamedWithItsState() {
        assertEquals("Think harder", SpokenText.THINK_HARDER)
        assertEquals("On", SpokenText.THINK_HARDER_ON)
        assertEquals("Off", SpokenText.THINK_HARDER_OFF)
    }

    @Test
    fun aNoteIsReadAsANote() {
        assertEquals("Note: The launch moved to June.", SpokenText.Project.note("The launch moved to June."))
    }

    @Test
    fun aNoteActionCarriesTheNoteSoRowsCanBeToldApart() {
        assertEquals("Edit note: Budget is 10k.", SpokenText.Project.noteAction("Edit", "Budget is 10k."))
        // A long note is cut at a word boundary within 40 characters, marked as cut.
        assertEquals(
            "Delete note: The launch moved to the second week of...",
            SpokenText.Project.noteAction("Delete", "The launch moved to the second week of June, after the review."),
        )
        // Whitespace runs read as one space, the way the note is stored.
        assertEquals("Edit note: one two", SpokenText.Project.noteAction("Edit", " one\n two "))
    }

    @Test
    fun aNoteGroupHeadingSaysWhereTheNotesCameFrom() {
        assertEquals(
            "Notes from Launch plan, 3 notes, Nov 2, 2025",
            SpokenText.Project.noteGroup("Launch plan", "3 notes, Nov 2, 2025"),
        )
    }

    @Test
    fun theOpenChatLinkSaysWhatItOpens() {
        // A note group's heading is the link: TalkBack reads the heading, then "Double tap to
        // open the chat".
        assertEquals("open the chat", SpokenText.Project.OPEN_CHAT)
    }

    @Test
    fun aProjectChatSaysWhetherItFeedsTheProject() {
        assertEquals("Launch, shared, feeds the project notes", SpokenText.Project.chat("Launch", shared = true))
        assertEquals("Side idea, private", SpokenText.Project.chat("Side idea", shared = false))
    }

    @Test
    fun theNotesMeterIsReadOnce() {
        assertEquals("Project notes use 41 of 600 tokens", SpokenText.Project.notesMeter(41, 600))
    }

    @Test
    fun theProjectScreensIconButtonsAreNamed() {
        assertEquals("Back", SpokenText.BACK)
        assertEquals("Delete project", SpokenText.Project.DELETE)
    }

    @Test
    fun aNewChatInAProjectSaysWhichProject() {
        assertEquals("New chat in project Trips", SpokenText.Project.newChatIn("Trips"))
        assertEquals("New chat in a project", SpokenText.Project.newChatIn(null))
    }

    @Test
    fun activityHeaderAnnouncesOnlyTheHeader() {
        val line = "Searched the web, used project notes"
        assertEquals("Activity: $line", SpokenText.activityHeader(line, failed = 0))
        assertEquals("Activity: $line, 1 failed", SpokenText.activityHeader(line, failed = 1))
        assertEquals("Activity: $line, 2 failed", SpokenText.activityHeader(line, failed = 2))
        // The live placeholder reads "Working", not "Working dot dot dot".
        assertEquals("Activity: Working", SpokenText.activityHeader("Working...", failed = 0))
    }
}
