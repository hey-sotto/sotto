// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.voice.enroll.AndroidVoiceprintVault
import com.doyledit.sotto.voice.enroll.SpeakerEmbedder
import com.doyledit.sotto.voice.oww.OpenWakeWordEngine
import com.doyledit.sotto.voice.oww.OwwDetector
import com.doyledit.sotto.voice.oww.TfliteOwwRuntime
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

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

    // Runs the overlay's microphone handoff. Process-scoped, not session-scoped, on purpose: the
    // release below must complete even though the assist session is being destroyed as it runs, or
    // the always-on listener never resumes and the wake word stays dead. The mutex serializes take
    // against release so a short-lived overlay cannot resume the loop before the take has paused it.
    private val handoffScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val handoffMutex = Mutex()

    /**
     * The assistant voice overlay is taking the exclusive microphone (issue #388). Flip
     * [overlayActive] at once so the in-app handoff stands down, then pause the always-on listener
     * and wait until its recorder is actually closed before running [onMicFree] (on the main
     * thread) so the overlay opens its own recorder into a free microphone rather than racing the
     * wake recorder's release. Bounded by [MIC_HANDOFF_TIMEOUT_MS] so a wedged release cannot hang
     * the overlay: on timeout it proceeds anyway, which is no worse than not awaiting at all.
     *
     * Arguments:
     *     onMicFree: Run on the main thread once the microphone is free (shows the overlay + starts
     *         capture).
     */
    fun acquireForOverlay(onMicFree: () -> Unit) {
        _overlayActive.value = true
        handoffScope.launch {
            handoffMutex.withLock {
                withTimeoutOrNull(MIC_HANDOFF_TIMEOUT_MS) { listener.pauseAndAwait() }
                withContext(Dispatchers.Main) { onMicFree() }
            }
        }
    }

    /**
     * The overlay is done with the microphone. Wait until its recorder is closed
     * ([awaitRecorderClosed], the overlay's [OnDeviceDictation.awaitReleased]) before resuming the
     * always-on listener and clearing [overlayActive], so the wake loop never reopens the mic while
     * the overlay's recorder is still closing (which throws "microphone unavailable" and makes the
     * loop give up, killing the wake word until the next foreground launch). Bounded by
     * [MIC_HANDOFF_TIMEOUT_MS]; on timeout it resumes anyway, so the loop always comes back.
     *
     * Arguments:
     *     awaitRecorderClosed: Suspends until the overlay's microphone is released.
     */
    fun releaseForOverlay(awaitRecorderClosed: suspend () -> Unit) {
        handoffScope.launch {
            handoffMutex.withLock {
                withTimeoutOrNull(MIC_HANDOFF_TIMEOUT_MS) { awaitRecorderClosed() }
                listener.resume()
                _overlayActive.value = false
            }
        }
    }

    /**
     * The microphone handoff between the app's own capture and this listener (see [AppMicPolicy]),
     * sharing the overlay handoff's mutex so the two never interleave.
     */
    internal val appMic: AppMicPolicy by lazy {
        AppMicPolicy(
            pauseAndAwait = { listener.pauseAndAwait() },
            resume = { listener.resume() },
            armed = { isArmed(appContext) },
            mutex = handoffMutex,
            timeoutMs = MIC_HANDOFF_TIMEOUT_MS,
        )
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
            diagnostics = DiagnosticsLog.get(appContext),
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
        // A recorder open/close settles in tens of milliseconds; this bound only exists so a
        // wedged handoff (a recorder that never releases) cannot hang the overlay or, worse, leave
        // the always-on listener paused forever. On timeout the handoff proceeds, which is exactly
        // the pre-await behavior, so it can only ever be as bad as before, never worse.
        private const val MIC_HANDOFF_TIMEOUT_MS = 2_000L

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
