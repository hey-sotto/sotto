// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.media.AudioAttributes
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Unit tests for [speechAudioUsage] (issue #289). Assistant-usage audio is muted at the mixer
 * for an app that is not the registered assistant, which is why spoken replies were routed as
 * media; once Sotto holds the role the honest usage is the assistant one, so the routing has
 * to follow the role rather than being pinned either way.
 */
class SpeechAudioUsageTest {
    @Test
    fun `the registered assistant speaks as an assistant`() {
        assertEquals(AudioAttributes.USAGE_ASSISTANT, speechAudioUsage(holdsAssistantRole = true))
    }

    @Test
    fun `without the role spoken replies route as media so they are audible`() {
        assertEquals(AudioAttributes.USAGE_MEDIA, speechAudioUsage(holdsAssistantRole = false))
    }
}
