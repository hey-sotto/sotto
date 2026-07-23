// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Reads and writes the app-wide [AppPreferences] (issue #299). Every edit is written straight
 * through, since the settings screen has no save button, and the [state] flow is what the theme
 * and the transcript recompose from.
 *
 * Two backing files, deliberately:
 *
 *  - the theme and the relay override live in this store's own file,
 *  - the text scale lives under the transcript's pinch-to-zoom key in [chatPreferences], so the
 *    settings chips and the pinch gesture are two ways of setting one persisted value rather
 *    than two settings that drift apart. Existing installs keep the scale they pinched to.
 *
 * A process singleton (see [forContext]) so a pinch in the transcript and a chip in settings
 * update the same flow.
 *
 * Arguments:
 *     appPreferences: The settings-owned preference file.
 *     chatPreferences: The conversation's preference file, home of the text scale.
 */
class AppPreferencesStore(
    private val appPreferences: PreferenceBackend,
    private val chatPreferences: PreferenceBackend,
) {
    private val _state = MutableStateFlow(load())

    /** The current preferences; the theme and transcript recompose from this. */
    val state: StateFlow<AppPreferences> = _state.asStateFlow()

    /** Choose how dark the canvas is. */
    fun setTheme(theme: ThemeMode) {
        appPreferences.putString(KEY_THEME, theme.name)
        _state.value = _state.value.copy(theme = theme)
    }

    /**
     * Set the transcript text multiplier, clamped to the zoom range.
     *
     * Arguments:
     *     scale: The requested multiplier, from a settings chip or a pinch.
     */
    fun setTextScale(scale: Float) {
        val clamped = scale.coerceIn(MIN_TEXT_SCALE, MAX_TEXT_SCALE)
        chatPreferences.putFloat(KEY_TEXT_SCALE, clamped)
        _state.value = _state.value.copy(textScale = clamped)
    }

    /**
     * Pin the relay the link should prefer, or clear the override.
     *
     * Arguments:
     *     url: A validated relay URL (see [parseRelayOverride]), or null to fall back to the
     *         relay the paired Mac advertised.
     */
    fun setRelayUrl(url: String?) {
        appPreferences.putString(KEY_RELAY_URL, url)
        _state.value = _state.value.copy(relayUrl = url)
    }

    /**
     * Re-read the backing files. The store is a process singleton holding its values in memory,
     * so the data reset (which clears the files underneath it) has to say when they moved.
     */
    fun reload() {
        _state.value = load()
    }

    // A theme written by a newer build, or a scale from a hand-edited file, must not strand the
    // app on a value it cannot render: both fall back into range.
    private fun load(): AppPreferences {
        val stored = appPreferences.string(KEY_THEME)
        return AppPreferences(
            theme = ThemeMode.entries.firstOrNull { it.name == stored } ?: ThemeMode.NEAR_BLACK,
            textScale = chatPreferences.float(KEY_TEXT_SCALE, 1f).coerceIn(MIN_TEXT_SCALE, MAX_TEXT_SCALE),
            relayUrl = appPreferences.string(KEY_RELAY_URL),
        )
    }

    companion object {
        /** This store's own preference file, cleared by the settings data reset. */
        const val FILE: String = "app_prefs"

        /** The conversation's preference file, home of the pinch-to-zoom text scale. */
        const val CHAT_FILE: String = "chat_prefs"

        private const val KEY_THEME = "theme"
        private const val KEY_TEXT_SCALE = "text_scale"
        private const val KEY_RELAY_URL = "relay_url"

        @Volatile
        private var instance: AppPreferencesStore? = null

        /** The process-wide store, shared by the theme, the transcript, and settings. */
        fun forContext(context: Context): AppPreferencesStore =
            instance ?: synchronized(this) {
                instance ?: AppPreferencesStore(
                    PreferenceBackend.forFile(context, FILE),
                    PreferenceBackend.forFile(context, CHAT_FILE),
                ).also { instance = it }
            }
    }
}
