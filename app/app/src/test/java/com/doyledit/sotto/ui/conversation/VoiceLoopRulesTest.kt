// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The voice loop's rule for what follows a spoken reply, shared by in-app voice mode and the wake
 * overlay: hands-free always listens again, and push-to-talk listens again only when the reply
 * asked the owner something, so "Which Mom, mobile or home?" can be answered without a tap.
 */
class VoiceLoopRulesTest {
    @Test
    fun replyEndingInQuestionReopensMic() {
        assertEquals(VoicePhase.Listening, phaseAfterReply("What should the text say?", handsFree = false))
        assertEquals(VoicePhase.Listening, phaseAfterReply("  Mobile or home? \n", handsFree = false))
        assertEquals(VoicePhase.Listening, phaseAfterReply("Which one, **mobile or home?**", handsFree = false))
        assertEquals(VoicePhase.Idle, phaseAfterReply("Sent.", handsFree = false))
        assertEquals(VoicePhase.Idle, phaseAfterReply("Is it? No, it is done.", handsFree = false))
        assertEquals(VoicePhase.Idle, phaseAfterReply("", handsFree = false))
        // Hands-free reopens the mic after every reply already.
        assertEquals(VoicePhase.Listening, phaseAfterReply("Sent.", handsFree = true))
        assertEquals(VoicePhase.Listening, phaseAfterReply("Anything else?", handsFree = true))
    }
}
