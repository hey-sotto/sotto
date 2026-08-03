// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import com.doyledit.sotto.voice.enroll.AndroidVoiceprintVault
import com.doyledit.sotto.voice.enroll.SpeakerEmbedder
import com.doyledit.sotto.voice.oww.OpenWakeWordEngine
import com.doyledit.sotto.voice.oww.OwwDetector
import com.doyledit.sotto.voice.oww.TfliteOwwRuntime
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * The process-scoped hotword graph (issue #288): one [WakeWordListener] over the microphone and
 * the sherpa keyword spotter, plus the [WakeWordEvents] latch the UI consumes.
 *
 * A singleton because two callers share it: the foreground
 * [com.doyledit.sotto.WakeWordService] runs the listener, and the conversation screen pauses it
 * whenever the app itself needs the microphone (voice mode or composer dictation) and consumes
 * the wake it fired. Building the spotter is deferred to the listener's first run, so touching
 * this from the UI costs nothing.
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 */
class WakeWord private constructor(context: Context) {
    private val appContext = context.applicationContext

    /** The current per-user detection threshold, read fresh so a service re-arm after the user
     * calibrates or moves the slider builds the engine with the new value. */
    private val wakeThreshold: Float
        get() = VoicePreferencesStore.forContext(appContext).state.value.wakeThreshold

    /** The pending wake a composition acts on (see [WakeWordEvents]). */
    val events: WakeWordEvents = WakeWordEvents()

    private val _overlayActive = MutableStateFlow(false)

    /**
     * Whether the assistant voice overlay (issue #388) currently holds the microphone. The
     * overlay lives in a session window outside the activity, and it pauses this listener
     * itself; this flag tells the in-app [com.doyledit.sotto.ui.conversation.WakeWordHandoff]
     * to stand down too, so a foreground activity does not [WakeWordListener.resume] the loop
     * back onto the mic the overlay is using. It matters only when the app is foreground while
     * the overlay is up; in the usual background wake the activity is not composing at all.
     */
    val overlayActive: StateFlow<Boolean> = _overlayActive.asStateFlow()

    /** The overlay reports here when it takes and releases the microphone. */
    fun setOverlayActive(active: Boolean) {
        _overlayActive.value = active
    }

    /** The hotword loop. Run by the foreground service; paused by whoever takes the mic. */
    val listener: WakeWordListener =
        WakeWordListener(
            source = MicrophoneFrameSource(),
            // The phrase-trained openWakeWord model replaces sherpa's open-vocabulary spotter,
            // which under-triggered on "Hey Sotto" (issue #288). Its front-end and classifier
            // run on TFLite (see TfliteOwwRuntime); SherpaWakeWordEngine is retained for reference.
            // The detection threshold is the per-user value (enrollment calibration or the manual
            // slider), read at build time; a change re-arms the service to pick it up (#390).
            engineFactory = {
                OpenWakeWordEngine(
                    runtime = TfliteOwwRuntime.fromAssets(appContext.assets),
                    detector = OwwDetector(threshold = wakeThreshold),
                )
            },
            // The optional voice-match gate, built fresh per run so a re-arm after the user
            // enrolls (or changes the setting) picks it up. Falls open unless voice match is on
            // and a voiceprint is enrolled (#390).
            gateFactory = { buildGate() },
        )

    private fun buildGate(): WakeGate {
        val prefs = VoicePreferencesStore.forContext(appContext).state.value
        if (!prefs.voiceMatchEnabled) return WakeGate.ALLOW_ALL
        val voiceprints = AndroidVoiceprintVault.forContext(appContext).load()
        return voiceprints?.let {
            SpeakerVerifyingGate(
                voiceprints = it,
                threshold = prefs.speakerThreshold,
                embedderFactory = { SpeakerEmbedder.fromAssetsOrNull(appContext.assets) },
            )
        } ?: WakeGate.ALLOW_ALL
    }

    companion object {
        @Volatile
        private var instance: WakeWord? = null

        /** The process-wide hotword graph, built on first use. */
        fun getInstance(context: Context): WakeWord =
            instance ?: synchronized(this) {
                instance ?: WakeWord(context).also { instance = it }
            }

        /**
         * Whether the always-listening loop may run: the user turned the wake word on and the
         * microphone permission is actually granted. Both halves are required, so a revoked
         * permission silently stops the loop rather than holding a microphone notification that
         * can never hear anything.
         *
         * Arguments:
         *     context: The context whose permissions are checked.
         */
        fun isArmed(context: Context): Boolean {
            if (!VoicePreferencesStore.forContext(context).state.value.wakeWord) return false
            return context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
        }
    }
}
