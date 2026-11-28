// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.doyledit.sotto.settings.FakePreferenceBackend
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The persisted voice defaults, edited from two places that share one value: the
 * in-conversation voice sheet and the voice-defaults section of settings (issue #299).
 *
 * The load-bearing rules: the wake word is off until the user turns it on, since an always-open
 * microphone is never a choice the app makes on its own; an unreadable stored mode falls back
 * rather than throwing; and the store re-reads on demand, because the settings data reset clears
 * the file underneath a live instance.
 */
class VoicePreferencesStoreTest {
    @Test
    fun freshInstallLeavesTheWakeWordOff() {
        assertFalse(VoicePreferencesStore(FakePreferenceBackend()).state.value.wakeWord)
    }

    @Test
    fun everyPreferenceSurvivesARelaunch() {
        val backend = FakePreferenceBackend()
        val chosen =
            VoicePreferences(
                speakerId = VOICE_OPTIONS.last().speakerId,
                speed = PACE_OPTIONS.last().speed,
                mode = VoiceInputMode.PUSH_TO_TALK,
                wakeWord = true,
                wakeThreshold = 0.22f,
                voiceMatchEnabled = true,
                speakerThreshold = 0.6f,
                voiceMatchSelfConsistency = 0.88f,
                quickCommands = false,
            )

        VoicePreferencesStore(backend).update(chosen)

        assertEquals(chosen, VoicePreferencesStore(backend).state.value)
    }

    @Test
    fun quickCommandsAreOnForAFreshInstallAndStayOffOnceTurnedOff() {
        val backend = FakePreferenceBackend()
        assertTrue(VoicePreferencesStore(backend).state.value.quickCommands)

        VoicePreferencesStore(backend).update(VoicePreferences(quickCommands = false))

        assertFalse(VoicePreferencesStore(backend).state.value.quickCommands)
    }

    @Test
    fun anUnknownStoredModeFallsBackToTheDefault() {
        val backend = FakePreferenceBackend(mapOf("mode" to "TELEPATHY"))

        assertEquals(VoiceInputMode.HANDS_FREE, VoicePreferencesStore(backend).state.value.mode)
    }

    @Test
    fun reloadPicksUpAClearedFile() {
        val backend = FakePreferenceBackend()
        val store = VoicePreferencesStore(backend)
        store.update(VoicePreferences(wakeWord = true))

        backend.clear()
        store.reload()

        assertEquals(VoicePreferences(), store.state.value)
    }
}
