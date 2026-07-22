// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** How voice mode captures speech. */
enum class VoiceInputMode { HANDS_FREE, PUSH_TO_TALK }

/** A named Kokoro voice: the label shown in settings and the speaker id passed to the model. */
data class VoiceOption(
    val label: String,
    val speakerId: Int,
)

/** A named speaking pace: the label shown in settings and the Kokoro speed multiplier. */
data class PaceOption(
    val label: String,
    val speed: Float,
)

/** The voices offered in settings (a curated subset of Kokoro en v0.19's 11 speakers). */
val VOICE_OPTIONS =
    listOf(
        VoiceOption("Bella", 1),
        VoiceOption("Sarah", 3),
        VoiceOption("Adam", 5),
        VoiceOption("Emma", 7),
        VoiceOption("George", 9),
    )

/** The paces offered in settings. Kokoro's speed is a multiplier: larger is faster. */
val PACE_OPTIONS =
    listOf(
        PaceOption("Slow", 0.8f),
        PaceOption("Normal", 1.0f),
        PaceOption("Fast", 1.2f),
    )

/**
 * The user's voice-mode preferences: which voice speaks, how fast, the input mode, and
 * whether the "Hey Sotto" wake word listens in the background. [wakeWord] is off by default:
 * an always-open microphone is a deliberate choice, never one the app makes for the user.
 */
data class VoicePreferences(
    val speakerId: Int = VOICE_OPTIONS.first().speakerId,
    val speed: Float = 1.0f,
    val mode: VoiceInputMode = VoiceInputMode.HANDS_FREE,
    val wakeWord: Boolean = false,
)

/**
 * Reads and writes the voice-mode [VoicePreferences], persisted so a chosen voice, pace,
 * and mode survive a relaunch. Backed by [android.content.SharedPreferences] (the app is
 * otherwise pre-DataStore); the interface keeps callers off the storage mechanism.
 */
class VoicePreferencesStore(
    context: Context,
) {
    private val prefs = context.getSharedPreferences(FILE, Context.MODE_PRIVATE)
    private val _state = MutableStateFlow(load())
    val state: StateFlow<VoicePreferences> = _state.asStateFlow()

    fun update(preferences: VoicePreferences) {
        _state.value = preferences
        prefs
            .edit()
            .putInt(KEY_SPEAKER, preferences.speakerId)
            .putFloat(KEY_SPEED, preferences.speed)
            .putString(KEY_MODE, preferences.mode.name)
            .putBoolean(KEY_WAKE_WORD, preferences.wakeWord)
            .apply()
    }

    private fun load(): VoicePreferences {
        val default = VoicePreferences()
        val mode =
            runCatching { VoiceInputMode.valueOf(prefs.getString(KEY_MODE, default.mode.name)!!) }
                .getOrDefault(default.mode)
        return VoicePreferences(
            speakerId = prefs.getInt(KEY_SPEAKER, default.speakerId),
            speed = prefs.getFloat(KEY_SPEED, default.speed),
            mode = mode,
            wakeWord = prefs.getBoolean(KEY_WAKE_WORD, default.wakeWord),
        )
    }

    private companion object {
        const val FILE = "voice_prefs"
        const val KEY_SPEAKER = "speaker_id"
        const val KEY_SPEED = "speed"
        const val KEY_MODE = "mode"
        const val KEY_WAKE_WORD = "wake_word"
    }
}
