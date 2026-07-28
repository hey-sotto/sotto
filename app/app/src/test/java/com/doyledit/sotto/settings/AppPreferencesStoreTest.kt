// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * The app-wide preference store behind the settings screen (issue #299): the theme, the
 * default text size, and the relay override.
 *
 * The rules under test: a fresh install reads the documented defaults, every edit survives a
 * relaunch, a garbage or newer-build value falls back rather than crashing, the text scale is
 * clamped to the same range the transcript pinch uses, and the text scale is stored under the
 * pinch-to-zoom key so the two ways of setting it are one persisted value.
 */
class AppPreferencesStoreTest {
    private fun store(
        app: FakePreferenceBackend = FakePreferenceBackend(),
        chat: FakePreferenceBackend = FakePreferenceBackend(),
    ) = AppPreferencesStore(app, chat)

    @Test
    fun freshInstallReadsTheDocumentedDefaults() {
        val preferences = store().state.value

        assertEquals(ThemeMode.NEAR_BLACK, preferences.theme)
        assertEquals(1f, preferences.textScale, 0f)
        assertNull(preferences.relayUrl)
    }

    @Test
    fun themeEditSurvivesARelaunch() {
        val app = FakePreferenceBackend()
        store(app = app).setTheme(ThemeMode.TRUE_BLACK)

        assertEquals(ThemeMode.TRUE_BLACK, store(app = app).state.value.theme)
    }

    @Test
    fun anUnknownStoredThemeFallsBackToTheDefault() {
        val app = FakePreferenceBackend(mapOf("theme" to "SEPIA"))

        assertEquals(ThemeMode.NEAR_BLACK, store(app = app).state.value.theme)
    }

    @Test
    fun textScaleIsStoredUnderThePinchToZoomKeySoBothPathsShareOneValue() {
        val chat = FakePreferenceBackend()
        val subject = store(chat = chat)

        subject.setTextScale(TextSizeOption.LARGE.scale)

        assertEquals(TextSizeOption.LARGE.scale, chat.float("text_scale", 1f), 0f)
        assertEquals(TextSizeOption.LARGE.scale, subject.state.value.textScale, 0f)
    }

    @Test
    fun textScaleIsClampedToTheZoomRange() {
        val subject = store()

        subject.setTextScale(99f)
        assertEquals(MAX_TEXT_SCALE, subject.state.value.textScale, 0f)

        subject.setTextScale(0f)
        assertEquals(MIN_TEXT_SCALE, subject.state.value.textScale, 0f)
    }

    @Test
    fun anOutOfRangeStoredScaleIsClampedOnRead() {
        val chat = FakePreferenceBackend(mapOf("text_scale" to 40f))

        assertEquals(MAX_TEXT_SCALE, store(chat = chat).state.value.textScale, 0f)
    }

    @Test
    fun relayOverrideSurvivesARelaunchAndBlankClearsIt() {
        val app = FakePreferenceBackend()

        store(app = app).setRelayUrl("https://relay.example.org")
        assertEquals("https://relay.example.org", store(app = app).state.value.relayUrl)

        store(app = app).setRelayUrl(null)
        assertNull(store(app = app).state.value.relayUrl)
    }
}
