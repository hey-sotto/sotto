// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.util.Log
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.WakeEvent
import com.doyledit.sotto.diagnostics.WakeKind
import com.doyledit.sotto.voice.enroll.RawAudioRing
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** A wake phrase the spotter heard: the phrase itself and the clock reading it fired at. */
data class WakeWordDetection(
    val keyword: String,
    val atMillis: Long,
)

/** What the hotword loop is doing: listening, deliberately paused, or stopped on an error. */
data class WakeWordState(
    val listening: Boolean = false,
    val paused: Boolean = false,
    val error: String? = null,
)

/** A source of 16 kHz mono float frames. The microphone on device, a fake in tests. */
fun interface AudioFrameSource {
    /** Open the source and emit frames until the collector is cancelled. */
    fun frames(): Flow<FloatArray>
}

/**
 * The keyword spotter behind the hotword loop: fed frames, it names the phrase it heard.
 * The device implementation is [SherpaWakeWordEngine]; this seam keeps [WakeWordListener]
 * (the part with the interesting behavior) testable without a model or a microphone.
 */
interface WakeWordEngine {
    /** Feed one frame of 16 kHz mono samples; returns the spotted phrase, or null for none. */
    fun accept(samples: FloatArray): String?

    /** Drop any partial hypothesis, so a phrase is reported once and not frame after frame. */
    fun reset()

    /** Release the native model. */
    fun close()

    /**
     * The peak score of the run behind the last detection, for the diagnostics log (issue #464).
     * Null for an engine that does not score.
     */
    val lastDetectionPeak: Float? get() = null

    /** The score a hop must reach to count as hot, or null for an engine that does not score. */
    val threshold: Float? get() = null

    /**
     * The peak of a run that came close and did not fire, seen since the last call; reading clears
     * it. Null when there is none, and always null for an engine that does not score.
     */
    fun takeNearMissPeak(): Float? = null
}

/**
 * The always-listening "Hey Sotto" loop (issue #288, part of the voice-invocation epic #282).
 * It owns nothing heavier than a frame source and a keyword spotter: frames flow from the
 * microphone into the spotter, and a spotted phrase becomes a [WakeWordDetection] that
 * [com.doyledit.sotto.WakeWordService] turns into a hands-free voice turn.
 *
 * Three behaviors matter beyond plumbing:
 *
 * - **Refractory window.** A phrase fires once per [refractoryMillis]. The spotter is reset on
 *   every spot (so a stale partial cannot re-report it), and a second spot inside the window is
 *   dropped, so a phrase said twice quickly opens one turn rather than two.
 * - **Pausing releases the microphone.** Only one part of the app may capture at a time, so
 *   voice mode and composer dictation pause the loop while they hold the microphone. Pausing
 *   cancels the frame collection, which closes the recorder, and [pauseAndAwait] returns only
 *   once that has actually happened; [resume] opens a fresh recorder.
 * - **Giving up is terminal, per run.** A spotter that cannot load, or a microphone that
 *   fails, records the reason in [state] and ends [run] rather than spinning a retry loop that
 *   would hold the microphone notification for nothing. The service stops itself when [run]
 *   returns, and a later [run] starts from a clean state, so the next foreground start retries.
 *
 * A fourth behavior arrived with the optional voice-match gate (issue #390): a rolling window of
 * the raw capture audio is kept (ephemeral, discarded as it rolls, matching "audio is
 * ephemeral"), and a spotted phrase is offered to [gateFactory]'s gate before it is emitted. The
 * default gate admits everything; the speaker-verification gate admits a detection only when it
 * sounds like the enrolled owner. A suppressed detection does not consume the refractory window,
 * so a rejected non-owner phrase never delays the owner's next one.
 *
 * Arguments:
 *     source: Where 16 kHz mono frames come from.
 *     engineFactory: Builds the keyword spotter on each run; may throw if the model is absent.
 *     gateFactory: Builds the wake gate on each run, so a re-arm after the user changes voice
 *         match rebuilds it. Defaults to admitting every detection.
 *     refractoryMillis: How long after a detection further ones are suppressed.
 *     windowSamples: How much trailing audio to keep for the gate (24 000 is 1.5 s at 16 kHz).
 *     clock: Wall-clock milliseconds, injected so tests need no virtual time.
 *     diagnostics: Where wake scores and near misses go (issue #464). [DiagnosticsLog.record] never
 *         blocks, so the audio loop does not wait on it.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seams for tests; one cohesive loop
class WakeWordListener(
    private val source: AudioFrameSource,
    private val engineFactory: () -> WakeWordEngine,
    private val gateFactory: () -> WakeGate = { WakeGate.ALLOW_ALL },
    private val refractoryMillis: Long = DEFAULT_REFRACTORY_MILLIS,
    private val windowSamples: Int = DEFAULT_WINDOW_SAMPLES,
    private val clock: () -> Long = System::currentTimeMillis,
    private val diagnostics: DiagnosticsLog = DiagnosticsLog.None,
) {
    private val audioRing = RawAudioRing(windowSamples)
    private var gate: WakeGate = WakeGate.ALLOW_ALL
    private val _state = MutableStateFlow(WakeWordState())
    val state: StateFlow<WakeWordState> = _state.asStateFlow()

    private val _detections =
        MutableSharedFlow<WakeWordDetection>(
            extraBufferCapacity = 1,
            onBufferOverflow = BufferOverflow.DROP_OLDEST,
        )

    /** Wake phrases as they fire. A detection is dropped if nobody is collecting. */
    val detections: SharedFlow<WakeWordDetection> = _detections.asSharedFlow()

    private val paused = MutableStateFlow(false)
    private val runMutex = Mutex()
    private var lastDetectionAt: Long? = null
    private var framesSeen = false
    private var lastNearMissAt: Long? = null
    private var pendingNearMiss: Float? = null

    // The log's clear count when the held miss began, so a miss held across an erase is dropped.
    private var pendingClears = 0L

    /** Stop capturing and release the microphone for another part of the app. */
    fun pause() {
        paused.value = true
    }

    /**
     * Pause, and wait until the recorder is actually released. The microphone is exclusive, so
     * a caller that is about to capture wants this rather than [pause]: `collectLatest` runs
     * the stand-down only after the previous capture has fully unwound, which is what makes
     * "not listening" mean "the recorder is closed". Returns at once when the loop is not
     * running (an unarmed wake word holds nothing).
     */
    suspend fun pauseAndAwait() {
        pause()
        state.first { !it.listening }
    }

    /** Resume capturing after a [pause]. A no-op when the loop is not paused. */
    fun resume() {
        paused.value = false
    }

    /**
     * Run the loop until it is cancelled or gives up. Called by the hotword foreground service;
     * cancelling it releases the microphone, the model, and the gate.
     *
     * Serialized on this process-scoped singleton by [runMutex]: a re-arm (the service stopped and
     * immediately started when the user changes the threshold or voice match) launches a fresh
     * `run()` that waits for the previous one to fully release its engine, gate, and recorder
     * before arming. The earlier `compareAndSet` guard instead *refused* the overlapping start and
     * returned at once, which let the service `stopSelf()` and left the wake word dead after an
     * enrollment accept. Because every start is always preceded by a stop (the loop is cancelled),
     * the waiter is guaranteed to be released rather than blocking forever.
     */
    @OptIn(ExperimentalCoroutinesApi::class)
    suspend fun run() {
        runMutex.withLock {
            // A fresh run starts from a clean slate, so a failure recorded by the previous one
            // cannot make this one look broken before it has tried anything.
            _state.value = WakeWordState()
            val engine =
                runCatching(engineFactory).getOrElse { error ->
                    Log.e(TAG, "wake-word model failed to load", error)
                    _state.value = WakeWordState(error = MODEL_ERROR)
                    return
                }
            // A gate that fails to build falls open: voice match is optional and must never stop
            // the wake word from working.
            gate =
                runCatching(gateFactory).getOrElse { error ->
                    Log.w(TAG, "wake gate failed to build; admitting every detection", error)
                    WakeGate.ALLOW_ALL
                }
            try {
                paused.collectLatest { isPaused -> if (isPaused) standBy(engine) else listen(engine) }
            } catch (stopped: LoopStopped) {
                Log.w(TAG, "wake word gave up: ${stopped.message}")
            } finally {
                engine.close()
                gate.close()
                _state.update { it.copy(listening = false) }
            }
        }
    }

    /** Hold the model loaded (re-entry is instant) but let go of the microphone. */
    private fun standBy(engine: WakeWordEngine) {
        engine.reset()
        flushPendingNearMiss(engine)
        _state.update { it.copy(listening = false, paused = true) }
    }

    @Suppress("TooGenericExceptionCaught")
    private suspend fun listen(engine: WakeWordEngine) {
        _state.update { it.copy(listening = true, paused = false, error = null) }
        framesSeen = false
        audioRing.clear()
        val failure =
            try {
                source.frames().collect { samples -> onFrame(engine, samples) }
                // The source ended on its own (the recorder closed); stop rather than reopen.
                _state.update { it.copy(listening = false) }
                null
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                Log.e(TAG, "wake-word capture failed", error)
                _state.update { it.copy(listening = false, error = error.message ?: CAPTURE_ERROR) }
                error
            }
        throw LoopStopped(failure?.message ?: CAPTURE_ENDED, failure)
    }

    private suspend fun onFrame(
        engine: WakeWordEngine,
        samples: FloatArray,
    ) {
        // One line the first time audio actually reaches the spotter, so a silent
        // non-detection ("wake word spotted" never logs) can be told apart from a dead
        // microphone (this never logs). Reset each fresh capture via [framesSeen].
        if (!framesSeen) {
            framesSeen = true
            Log.i(TAG, "wake word capturing audio")
        }
        audioRing.append(samples)
        val keyword = engine.accept(samples)
        recordNearMiss(engine)
        keyword ?: return
        val now = clock()
        engine.reset()
        if (!admits(engine, now)) return
        lastDetectionAt = now
        Log.i(TAG, "wake word spotted")
        _detections.emit(WakeWordDetection(keyword, now))
    }

    // Whether a spotted phrase may fire: past the refractory window, and past the voice-match
    // gate on the trailing audio window. A rejection is not counted against the refractory window
    // (lastDetectionAt is set only on a real emit), so a non-owner phrase never delays the owner's.
    private fun admits(
        engine: WakeWordEngine,
        now: Long,
    ): Boolean {
        val last = lastDetectionAt
        if (last != null && now - last < refractoryMillis) return false
        val allowed = gate.allow(audioRing.snapshot())
        if (!allowed) Log.i(TAG, "wake suppressed by voice match")
        recordWake(engine, now, if (allowed) WakeKind.ACCEPTED else WakeKind.VOICE_MATCH_REJECTED)
        return allowed
    }

    // Diagnostics (issue #464). Only an engine that scores records anything. record never blocks.
    private fun recordWake(
        engine: WakeWordEngine,
        now: Long,
        kind: WakeKind,
    ) {
        val peak = engine.lastDetectionPeak ?: return
        val threshold = engine.threshold ?: return
        diagnostics.record(WakeEvent(now, kind, peak, threshold, gate.lastScore))
    }

    // A near miss held by the window is recorded now rather than lost when the loop pauses (the
    // owner's next try may have fired the wake, and the earlier misses are what they need to read).
    private fun flushPendingNearMiss(engine: WakeWordEngine) {
        val peak = pendingNearMiss ?: return
        pendingNearMiss = null
        val threshold = engine.threshold ?: return
        val now = clock()
        lastNearMissAt = now
        // Refused by the log when a clear came between the miss and now.
        diagnostics.recordUnlessCleared(
            WakeEvent(now, WakeKind.NEAR_MISS, peak, threshold, matchScore = null),
            pendingClears,
        )
    }

    // A long utterance is one near miss per window, not one per hop. A miss refused by the window
    // is held, and the largest held peak is recorded once the window has passed, so the log keeps
    // the miss the owner needs to read, not just the first.
    private fun recordNearMiss(engine: WakeWordEngine) {
        val taken = engine.takeNearMissPeak()
        if (pendingNearMiss != null && diagnostics.clears != pendingClears) pendingNearMiss = null
        if (taken != null) {
            if (pendingNearMiss == null) pendingClears = diagnostics.clears
            pendingNearMiss = maxOf(pendingNearMiss ?: taken, taken)
        }
        val peak = pendingNearMiss ?: return
        val now = clock()
        val last = lastNearMissAt
        val windowOpen = last == null || now - last !in 0 until NEAR_MISS_MIN_INTERVAL_MILLIS
        val threshold = if (windowOpen) engine.threshold else null
        if (threshold != null) {
            pendingNearMiss = null
            lastNearMissAt = now
            diagnostics.recordUnlessCleared(
                WakeEvent(now, WakeKind.NEAR_MISS, peak, threshold, matchScore = null),
                pendingClears,
            )
        }
    }
}

/** Unwinds [WakeWordListener.run] when the loop gives up; [WakeWordState.error] carries why. */
private class LoopStopped(
    message: String,
    cause: Throwable?,
) : Exception(message, cause)

private const val TAG = "SottoWakeWord"
private const val NEAR_MISS_MIN_INTERVAL_MILLIS = 2_000L
private const val MODEL_ERROR = "Wake word model failed to load"
private const val CAPTURE_ERROR = "Wake word capture failed"
private const val CAPTURE_ENDED = "Wake word capture ended"

/**
 * How long after a detection further ones are ignored. Long enough to cover the phrase plus
 * the command that follows it (which the spotter also hears), short enough that a second,
 * deliberate "Hey Sotto" a moment later still lands.
 */
const val DEFAULT_REFRACTORY_MILLIS: Long = 2_000

/**
 * How much trailing raw audio the loop keeps for the voice-match gate: 1.5 s at 16 kHz, enough
 * to cover a "Hey Sotto" plus a little silence. Rolling and discarded, never persisted.
 */
const val DEFAULT_WINDOW_SAMPLES: Int = 24_000
