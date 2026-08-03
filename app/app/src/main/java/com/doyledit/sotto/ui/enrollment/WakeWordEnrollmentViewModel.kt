// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.util.Log
import androidx.core.content.ContextCompat
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.enroll.AndroidVoiceprintVault
import com.doyledit.sotto.voice.enroll.EnrollmentSession
import com.doyledit.sotto.voice.enroll.EnrollmentSignal
import com.doyledit.sotto.voice.enroll.MicEnrollmentSession
import com.doyledit.sotto.voice.enroll.ReferenceBank
import com.doyledit.sotto.voice.enroll.VoiceDistinctivenessAssessor
import com.doyledit.sotto.voice.enroll.VoiceprintVault
import com.doyledit.sotto.voice.oww.WakeWordCalibration
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Drives wake-word enrollment (issue #390): the owner says "Hey Sotto" a few times, and from that
 * one pass the app both calibrates the detection threshold to their voice, mic, and room, and
 * (optionally, if a speaker model is staged) registers a voiceprint for the voice-match gate.
 *
 * The capture itself is device-only (microphone, models), behind the injected [EnrollmentSession];
 * everything this class does with the resulting signals (progress, the scrolling trace, the
 * threshold recommendation, the averaged voiceprint, the accept/redo transitions) is pure and
 * unit-tested with a fake session. The microphone is exclusive, so the session stands the
 * always-listening loop down for the duration and resumes it when the capture is cancelled.
 *
 * Arguments:
 *     session: The enrollment capture, one fresh run per [beginCapture].
 *     preferences: The voice preferences, written on accept (threshold, voice match, wake on).
 *     voiceprints: Where the averaged voiceprint is sealed, when voice match is kept.
 *     micGranted: Reads whether `RECORD_AUDIO` is held right now.
 *     target: How many utterances to capture before calibrating.
 *     clock: Wall-clock milliseconds, injected for the graph flash and tests.
 *     ioDispatcher: Where the voiceprint is written, off the main thread.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seam-injection point; MVI intents plus folds
class WakeWordEnrollmentViewModel(
    private val session: EnrollmentSession,
    private val preferences: VoicePreferencesStore,
    private val voiceprints: VoiceprintVault,
    private val micGranted: () -> Boolean,
    private val references: Array<FloatArray>? = null,
    private val target: Int = DEFAULT_TARGET,
    private val clock: () -> Long = System::currentTimeMillis,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : ViewModel() {
    private val _state =
        MutableStateFlow(
            EnrollmentUiState(
                micGranted = micGranted(),
                target = target,
                recommendedThreshold = preferences.state.value.wakeThreshold,
                manualThreshold = preferences.state.value.wakeThreshold,
            ),
        )

    /** The screen's single source of truth for everything but the fast graph data. */
    val state: StateFlow<EnrollmentUiState> = _state.asStateFlow()

    private val _graph = MutableStateFlow(GraphFrame())

    /** The ~10 Hz graph data, separate from [state] so a score redraws only the graph (in the draw
     * phase) rather than recomposing the whole screen, which dropped a frame per score. */
    val graph: StateFlow<GraphFrame> = _graph.asStateFlow()
    private var graphSeq = 0

    private val _effects = Channel<EnrollmentEffect>(Channel.BUFFERED)

    /** The one-shot effects the screen acts on. */
    val effects: Flow<EnrollmentEffect> = _effects.receiveAsFlow()

    private var captureJob: Job? = null
    private val embeddings = mutableListOf<FloatArray>()
    private val capturedPeaks = mutableListOf<Float>()

    // Utterances whose (off-thread) embedding has landed. Capture completes on this, not on the
    // peak count, so the last utterance's voiceprint is in before distinctiveness is assessed.
    private var embeddedCount = 0

    /** Begin, or resume after granting the microphone. Asks for the grant when it is missing. */
    fun onStart() {
        if (!micGranted()) {
            _state.value = _state.value.copy(micGranted = false)
            _effects.trySend(EnrollmentEffect.RequestMicPermission)
            return
        }
        _state.value = _state.value.copy(micGranted = true)
        beginCapture()
    }

    /** The microphone dialog answered; start if it was granted, else stay on the intro. */
    fun onPermissionResult() {
        val granted = micGranted()
        _state.value = _state.value.copy(micGranted = granted)
        if (granted && _state.value.phase == EnrollmentPhase.Intro) beginCapture()
    }

    /** Show the manual slider (advanced) or the guided capture. Either way capture keeps running. */
    fun onToggleAdvanced(advanced: Boolean) {
        _state.value = _state.value.copy(advanced = advanced)
    }

    /** Move the advanced threshold slider. */
    fun onManualThreshold(value: Float) {
        _state.value = _state.value.copy(manualThreshold = value.coerceIn(SLIDER_MIN, SLIDER_MAX))
    }

    /** Turn the voice-match gate on or off (only meaningful once a voiceprint was captured). */
    fun onToggleVoiceMatch(enabled: Boolean) {
        _state.value = _state.value.copy(voiceMatchEnabled = enabled)
    }

    /** Discard this run and capture again. */
    fun onRedo() {
        viewModelScope.launch {
            // Await the previous session's teardown (mic released) before opening a fresh capture,
            // or the two recorders race and the resumed always-on loop can grab the mic mid-restart.
            awaitCaptureStopped()
            _state.value =
                _state.value.copy(
                    phase = EnrollmentPhase.Intro,
                    captured = 0,
                    flashAt = null,
                    voiceMatchAvailable = false,
                    error = null,
                )
            beginCapture()
        }
    }

    /** Persist the calibrated threshold and the voice-match choice, then re-arm the wake word. */
    fun onAccept() {
        val current = _state.value
        // Voice match rides the guided flow only: advanced mode shows no distinctiveness or toggle,
        // so enrolling a voiceprint there would register one silently against the default threshold.
        val wantVoiceMatch = !current.advanced && current.voiceMatchAvailable && current.voiceMatchEnabled
        viewModelScope.launch {
            // Stop capturing and wait for the recorder/engine to be released before saving and
            // re-arming: it makes the voiceprint save read a settled embeddings set (no concurrent
            // append from a still-live advanced-mode capture) and keeps the re-armed wake service
            // from racing the enrollment recorder still closing.
            awaitCaptureStopped()
            // Voice match is only enabled if the voiceprint actually persisted: a storage failure
            // must not crash the accept, nor arm a gate with nothing to compare against. The
            // threshold and the wake word are still applied regardless.
            val voiceMatchSaved = wantVoiceMatch && embeddings.isNotEmpty() && saveVoiceprint()
            // Prefer the per-user threshold placed between the owner and their nearest reference
            // voice; fall back to the shipped default when there was nothing to calibrate against.
            val speakerThreshold =
                current.distinctiveness?.recommendedThreshold?.takeIf { voiceMatchSaved }
                    ?: preferences.state.value.speakerThreshold
            preferences.update(
                preferences.state.value.copy(
                    wakeWord = true,
                    wakeThreshold = current.activeThreshold,
                    voiceMatchEnabled = voiceMatchSaved,
                    speakerThreshold = speakerThreshold,
                    voiceMatchSelfConsistency =
                        current.distinctiveness?.selfConsistency?.takeIf { voiceMatchSaved }
                            ?: preferences.state.value.voiceMatchSelfConsistency,
                ),
            )
            _effects.trySend(EnrollmentEffect.Applied(wakeWordEnabled = true))
        }
    }

    private suspend fun saveVoiceprint(): Boolean =
        withContext(ioDispatcher) {
            runCatching { voiceprints.save(embeddings.toTypedArray()) }
                .onFailure { Log.w(TAG, "could not save the voiceprint; voice match left off", it) }
                .isSuccess
        }

    /** Stop capturing (the screen is leaving). Resumes the always-on loop via the session. */
    fun onStop() {
        stopCapture()
    }

    private fun beginCapture() {
        stopCapture()
        embeddings.clear()
        capturedPeaks.clear()
        embeddedCount = 0
        graphSeq = 0
        _graph.value = GraphFrame()
        _state.value = _state.value.copy(phase = EnrollmentPhase.Listening, error = null)
        captureJob = viewModelScope.launch { session.run().collect(::fold) }
    }

    private fun fold(signal: EnrollmentSignal) {
        when (signal) {
            is EnrollmentSignal.Score -> onScore(signal)
            is EnrollmentSignal.Captured -> onCaptured(signal.peak)
            is EnrollmentSignal.Embedded -> onEmbedded(signal.embeddings)
            is EnrollmentSignal.Failed -> _state.value = _state.value.copy(error = signal.reason)
        }
    }

    private fun onScore(signal: EnrollmentSignal.Score) {
        // The fast path: write only the graph flow, never _state, so a score does not recompose the
        // screen. The graph reads this in its draw phase.
        val trace = (_graph.value.trace + signal.score).takeLast(MAX_TRACE)
        _graph.value = GraphFrame(trace = trace, liveScore = signal.score, seq = ++graphSeq)
    }

    // The utterance closed: flash and fill a progress dot at once (the embedding follows in
    // [onEmbedded]), so the feedback is immediate rather than waiting on the voiceprint.
    private fun onCaptured(peak: Float) {
        capturedPeaks += peak
        _state.value = _state.value.copy(captured = capturedPeaks.size, flashAt = clock())
    }

    // The captured utterance's voiceprint landed. Capture completes here, once the last utterance
    // is embedded, so the distinctiveness read below sees the whole set.
    private fun onEmbedded(utterance: List<FloatArray>) {
        embeddings += utterance
        embeddedCount++
        val done = !_state.value.advanced && embeddedCount >= target
        _state.value =
            _state.value.copy(
                voiceMatchAvailable = _state.value.voiceMatchAvailable || utterance.isNotEmpty(),
                phase = if (done) EnrollmentPhase.Complete else _state.value.phase,
                recommendedThreshold =
                    if (done) WakeWordCalibration.recommend(capturedPeaks) else _state.value.recommendedThreshold,
                distinctiveness = if (done) assessDistinctiveness() else _state.value.distinctiveness,
            )
        if (done) stopCapture()
    }

    // How distinct the enrolled voice is from the bundled reference voices, when a speaker model
    // produced embeddings and the reference bank is present. Drives the strength readout and the
    // per-user acceptance threshold.
    private fun assessDistinctiveness() =
        references?.let { refs ->
            embeddings.takeIf { it.isNotEmpty() }?.let { es ->
                VoiceDistinctivenessAssessor.assess(es.toTypedArray(), refs)
            }
        }

    private fun stopCapture() {
        captureJob?.cancel()
        captureJob = null
    }

    // Stop capture and suspend until the session's teardown (recorder released, engine/embedder
    // closed, always-on loop resumed) has actually run, so a save or a re-arm that follows is not
    // racing a still-open recorder or a still-appending capture. The session's cleanup is
    // NonCancellable, so this join completes even though we cancel the job.
    private suspend fun awaitCaptureStopped() {
        captureJob?.cancelAndJoin()
        captureJob = null
    }

    override fun onCleared() {
        stopCapture()
        super.onCleared()
    }

    companion object {
        private const val TAG = "SottoEnroll"

        /** The advanced slider's range: the calibration's own floor and cap. */
        const val SLIDER_MIN: Float = WakeWordCalibration.SAFETY_FLOOR
        const val SLIDER_MAX: Float = WakeWordCalibration.MAX_THRESHOLD

        /** Build the flow over this device's microphone, models, and stores. */
        fun factory(context: Context): ViewModelProvider.Factory {
            val app = context.applicationContext
            return viewModelFactory {
                initializer {
                    WakeWordEnrollmentViewModel(
                        session = MicEnrollmentSession(app),
                        preferences = VoicePreferencesStore.forContext(app),
                        voiceprints = AndroidVoiceprintVault.forContext(app),
                        micGranted = {
                            ContextCompat.checkSelfPermission(app, Manifest.permission.RECORD_AUDIO) ==
                                PackageManager.PERMISSION_GRANTED
                        },
                        references = ReferenceBank.fromAssetsOrNull(app.assets),
                    )
                }
            }
        }
    }
}
