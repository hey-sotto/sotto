// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.Context
import com.doyledit.sotto.settings.PreferenceBackend
import com.doyledit.sotto.voice.oww.OwwDetector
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
    /** The "Hey Sotto" detection threshold, defaulting to the device-tuned ship value and
     * overridden by per-user enrollment calibration or the advanced manual slider (#390). */
    val wakeThreshold: Float = OwwDetector.DEFAULT_THRESHOLD,
    /** Whether a spotted wake must also match the enrolled voiceprint (#390). Off by default,
     * and only turned on once enrollment has captured a voiceprint to compare against; a
     * personalization gate, never authentication (a short phrase is little audio to verify on). */
    val voiceMatchEnabled: Boolean = false,
    /** The minimum cosine similarity a detection's voice must reach to pass the voice-match
     * gate. The default is deliberately lenient (recall over precision), tunable on device. */
    val speakerThreshold: Float = DEFAULT_SPEAKER_THRESHOLD,
    /** How consistent the enrollment utterances were (mean cosine to the voiceprint), kept so the
     * wake-word status screen can redraw the distinctiveness chart without re-recording (#390). */
    val voiceMatchSelfConsistency: Float = 0f,
    val quickCommands: Boolean = true,
)

/**
 * The default voice-match acceptance similarity for the trained text-dependent "Hey Sotto"
 * d-vector (#390). On the model's held-out data, different speakers cluster near cosine 0
 * (p95 ~0.40) while the enrolled owner scores high (EER point ~0.59), so 0.5 rejects the large
 * majority of other voices while staying lenient on the owner. Enrollment refines this per user
 * from their own voice versus the bundled reference voices; it stays a personalization gate,
 * never authentication.
 */
const val DEFAULT_SPEAKER_THRESHOLD: Float = 0.5f

/**
 * Reads and writes the voice-mode [VoicePreferences], persisted so a chosen voice, pace,
 * and mode survive a relaunch. Edited from two places that share one value: the in-conversation
 * voice sheet, and the voice-defaults section of settings.
 *
 * Backed by a [PreferenceBackend] over `SharedPreferences` (the read happens as the voice loop
 * starts, and the app is otherwise pre-DataStore); the seam keeps callers off the storage
 * mechanism and lets this store be unit-tested off-device.
 */
class VoicePreferencesStore(
    private val prefs: PreferenceBackend,
) {
    private val _state = MutableStateFlow(load())
    val state: StateFlow<VoicePreferences> = _state.asStateFlow()

    fun update(preferences: VoicePreferences) {
        _state.value = preferences
        prefs.putInt(KEY_SPEAKER, preferences.speakerId)
        prefs.putFloat(KEY_SPEED, preferences.speed)
        prefs.putString(KEY_MODE, preferences.mode.name)
        prefs.putBoolean(KEY_WAKE_WORD, preferences.wakeWord)
        prefs.putFloat(KEY_WAKE_THRESHOLD, preferences.wakeThreshold)
        prefs.putBoolean(KEY_VOICE_MATCH, preferences.voiceMatchEnabled)
        prefs.putFloat(KEY_SPEAKER_THRESHOLD, preferences.speakerThreshold)
        prefs.putFloat(KEY_SELF_CONSISTENCY, preferences.voiceMatchSelfConsistency)
        prefs.putBoolean(KEY_QUICK_COMMANDS, preferences.quickCommands)
    }

    /** Re-read the backing file, after the settings data reset cleared it underneath. */
    fun reload() {
        _state.value = load()
    }

    private fun load(): VoicePreferences {
        val default = VoicePreferences()
        val storedMode = prefs.string(KEY_MODE)
        return VoicePreferences(
            speakerId = prefs.int(KEY_SPEAKER, default.speakerId),
            speed = prefs.float(KEY_SPEED, default.speed),
            mode = VoiceInputMode.entries.firstOrNull { it.name == storedMode } ?: default.mode,
            wakeWord = prefs.boolean(KEY_WAKE_WORD, default.wakeWord),
            wakeThreshold = prefs.float(KEY_WAKE_THRESHOLD, default.wakeThreshold),
            voiceMatchEnabled = prefs.boolean(KEY_VOICE_MATCH, default.voiceMatchEnabled),
            speakerThreshold = prefs.float(KEY_SPEAKER_THRESHOLD, default.speakerThreshold),
            voiceMatchSelfConsistency = prefs.float(KEY_SELF_CONSISTENCY, default.voiceMatchSelfConsistency),
            quickCommands = prefs.boolean(KEY_QUICK_COMMANDS, default.quickCommands),
        )
    }

    companion object {
        /** The preference file these settings live in, cleared by the settings data reset. */
        const val FILE: String = "voice_prefs"

        private const val KEY_SPEAKER = "speaker_id"
        private const val KEY_SPEED = "speed"
        private const val KEY_MODE = "mode"
        private const val KEY_WAKE_WORD = "wake_word"
        private const val KEY_WAKE_THRESHOLD = "wake_threshold"
        private const val KEY_VOICE_MATCH = "voice_match"
        private const val KEY_SPEAKER_THRESHOLD = "speaker_threshold"
        private const val KEY_SELF_CONSISTENCY = "voice_match_self_consistency"
        private const val KEY_QUICK_COMMANDS = "quick_commands"

        /** The store over this app's real voice preference file. */
        fun forContext(context: Context): VoicePreferencesStore {
            val prefs = PreferenceBackend.forFile(context, FILE)
            return VoicePreferencesStore(prefs)
        }
    }
}
