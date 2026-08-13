// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.enroll.AndroidVoiceprintVault
import com.doyledit.sotto.voice.enroll.ReferenceBank
import com.doyledit.sotto.voice.enroll.VoiceDistinctiveness
import com.doyledit.sotto.voice.enroll.VoiceDistinctivenessAssessor
import com.doyledit.sotto.voice.enroll.VoiceprintVault
import com.doyledit.sotto.voice.oww.OwwDetector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * The wake-word status screen's state (issue #390): where the owner's current calibration sits,
 * so they can revisit it, flip voice match, or recalibrate without starting a capture blind.
 *
 * Arguments:
 *     loading: True until the stored voiceprint and preferences have been read.
 *     wakeWordOn: Whether the "Hey Sotto" wake word is currently on.
 *     wakeThreshold: The per-user detection threshold in effect.
 *     enrolled: Whether a voiceprint has been captured (voice match can be turned on).
 *     voiceMatchAvailable: Whether the speaker model and reference bank are present at all.
 *     voiceMatchEnabled: Whether "only wake for my voice" is on.
 *     distinctiveness: The stored calibration redrawn for the chart, or null when not enrolled.
 */
data class WakeWordStatusUiState(
    val loading: Boolean = true,
    val wakeWordOn: Boolean = false,
    val wakeThreshold: Float = OwwDetector.DEFAULT_THRESHOLD,
    val enrolled: Boolean = false,
    val voiceMatchAvailable: Boolean = false,
    val voiceMatchEnabled: Boolean = false,
    val distinctiveness: VoiceDistinctiveness? = null,
)

/** One-shot effects from the status screen. */
sealed interface WakeWordStatusEffect {
    /** A preference that affects the running loop changed; the screen re-arms the service. */
    data class ReArm(val wakeWordOn: Boolean) : WakeWordStatusEffect
}

/**
 * Drives the wake-word status screen (issue #390): it reads the current calibration and lets the
 * owner turn the wake word or voice match on and off, or head off to recalibrate. It owns no
 * capture, so it stays a plain state holder; the chart is rebuilt from the stored voiceprint and
 * the consistency enrollment saved, without re-recording.
 *
 * Arguments:
 *     preferences: The voice preferences (wake word, thresholds, voice match).
 *     voiceprints: Where the enrolled voiceprint is read from.
 *     references: The bundled reference voices, or null when the model is not staged.
 *     ioDispatcher: Where the voiceprint is read, off the main thread.
 */
class WakeWordStatusViewModel(
    private val preferences: VoicePreferencesStore,
    private val voiceprints: VoiceprintVault,
    private val references: Array<FloatArray>?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : ViewModel() {
    private val _state = MutableStateFlow(WakeWordStatusUiState())
    val state: StateFlow<WakeWordStatusUiState> = _state.asStateFlow()

    private val _effects = Channel<WakeWordStatusEffect>(Channel.BUFFERED)
    val effects: Flow<WakeWordStatusEffect> = _effects.receiveAsFlow()

    init {
        reload()
    }

    /** Re-read everything. Called on entry and whenever the screen resumes (after recalibrating). */
    fun reload() {
        viewModelScope.launch {
            preferences.reload()
            val prefs = preferences.state.value
            val voiceprintSet = withContext(ioDispatcher) { voiceprints.load() }
            val distinctiveness =
                if (voiceprintSet != null && references != null && prefs.voiceMatchSelfConsistency > 0f) {
                    VoiceDistinctivenessAssessor.describe(
                        voiceprintSet,
                        references,
                        prefs.voiceMatchSelfConsistency,
                        prefs.speakerThreshold,
                    )
                } else {
                    null
                }
            _state.value =
                WakeWordStatusUiState(
                    loading = false,
                    wakeWordOn = prefs.wakeWord,
                    wakeThreshold = prefs.wakeThreshold,
                    enrolled = voiceprintSet != null,
                    voiceMatchAvailable = references != null,
                    voiceMatchEnabled = prefs.voiceMatchEnabled,
                    distinctiveness = distinctiveness,
                )
        }
    }

    /** Turn the wake word on or off; the screen starts or stops the foreground service. */
    fun onToggleWakeWord(enabled: Boolean) {
        preferences.update(preferences.state.value.copy(wakeWord = enabled))
        _state.value = _state.value.copy(wakeWordOn = enabled)
        _effects.trySend(WakeWordStatusEffect.ReArm(wakeWordOn = enabled))
    }

    /** Turn "only wake for my voice" on or off. Requires an enrolled voiceprint to compare against. */
    fun onToggleVoiceMatch(enabled: Boolean) {
        if (!_state.value.enrolled) return
        preferences.update(preferences.state.value.copy(voiceMatchEnabled = enabled))
        _state.value = _state.value.copy(voiceMatchEnabled = enabled)
        _effects.trySend(WakeWordStatusEffect.ReArm(wakeWordOn = _state.value.wakeWordOn))
    }

    companion object {
        /** Build over this device's preferences, voiceprint vault, and reference bank. */
        fun factory(context: Context): ViewModelProvider.Factory {
            val app = context.applicationContext
            return viewModelFactory {
                initializer {
                    WakeWordStatusViewModel(
                        preferences = VoicePreferencesStore.forContext(app),
                        voiceprints = AndroidVoiceprintVault.forContext(app),
                        references = ReferenceBank.fromAssetsOrNull(app.assets),
                    )
                }
            }
        }
    }
}
