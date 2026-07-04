// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** Duration of one Opus frame, so a frame count is a duration in 20 ms units (audio.md 3.1). */
internal const val FRAME_DURATION_MS = 20

/**
 * Minimum captured speech before a turn is sent: 200 ms. A shorter press is discarded
 * client-side as a false trigger with no request (docs/specs/audio.md section 4, rule 5).
 */
internal const val MIN_SPEECH_FRAMES = 200 / FRAME_DURATION_MS

/**
 * Hard cap on one utterance: 30 s. On reaching it the client closes the body and
 * transcribes whatever arrived, without waiting for release (audio.md section 4, rule 5).
 */
internal const val MAX_UTTERANCE_FRAMES = 30_000 / FRAME_DURATION_MS

/**
 * Drives push-to-talk capture: reduces [PushToTalkIntent]s into an immutable
 * [PushToTalkUiState] exposed as a [StateFlow] (the MVI shape from CLAUDE.md).
 *
 * The button owns endpointing, not a VAD: pressing opens the microphone and streaming
 * captured Opus frames; releasing closes the uplink body, which is itself the
 * end-of-utterance signal (docs/specs/audio.md section 4). Two of that section's rules
 * are enforced here so a false trigger never reaches the Mac and a runaway press cannot
 * hold the body open forever:
 *
 *   - The uplink is only opened once [MIN_SPEECH_FRAMES] (200 ms) have been captured, so
 *     the first frames are buffered and a shorter tap is dropped with no request sent.
 *     Once opened, buffered frames flush first and the rest stream live as captured, so
 *     the body is streamed rather than held whole in memory.
 *   - Reaching [MAX_UTTERANCE_FRAMES] (30 s) closes the body and transcribes on its own,
 *     as if the button had been released.
 *
 * Every active turn owns its coroutines; [PushToTalkIntent.Cancel] (a barge-in or
 * dismissal) tears them down and returns to [PushToTalkPhase.Idle] with no transcript.
 *
 * Arguments:
 *     source: The live microphone, one Opus frame per emission.
 *     uploadClient: The streamed uplink to the Mac's transcription endpoint.
 */
class PushToTalkViewModel(
    private val source: AudioFrameSource,
    private val uploadClient: AudioUploadClient,
) : ViewModel() {
    private val _state = MutableStateFlow(PushToTalkUiState())
    val state: StateFlow<PushToTalkUiState> = _state.asStateFlow()

    private var captureJob: Job? = null
    private var uploadJob: Job? = null
    private var liveFrames: Channel<ByteArray>? = null
    private var uplinkOpened = false
    private var finalized = false

    fun onIntent(intent: PushToTalkIntent) {
        when (intent) {
            PushToTalkIntent.Press -> press()
            PushToTalkIntent.Release -> release()
            PushToTalkIntent.Cancel -> cancel()
        }
    }

    private fun press() {
        if (_state.value.phase != PushToTalkPhase.Idle) return
        uplinkOpened = false
        finalized = false
        val live = Channel<ByteArray>(Channel.UNLIMITED)
        liveFrames = live
        val preRoll = ArrayList<ByteArray>(MIN_SPEECH_FRAMES)
        _state.update { it.copy(phase = PushToTalkPhase.Listening, transcript = null, error = null) }
        captureJob =
            viewModelScope.launch {
                source
                    .frames()
                    .take(MAX_UTTERANCE_FRAMES)
                    .collect { frame ->
                        if (uplinkOpened) {
                            live.send(frame)
                        } else {
                            preRoll += frame
                            if (preRoll.size >= MIN_SPEECH_FRAMES) {
                                uplinkOpened = true
                                openUplink(preRoll.toList(), live)
                            }
                        }
                    }
                // The flow completed without a cancel: the 30 s cap fired (or the mic
                // stopped), so endpoint the turn as if the button were released.
                finish()
            }
    }

    private fun release() {
        if (_state.value.phase != PushToTalkPhase.Listening) return
        finish()
    }

    private fun cancel() {
        finalized = true
        stopCapture()
        uploadJob?.cancel()
        uploadJob = null
        _state.update { it.copy(phase = PushToTalkPhase.Idle, transcript = null, error = null) }
    }

    /** Stop the microphone and close the uplink body; safe to call from any terminal path. */
    private fun stopCapture() {
        captureJob?.cancel()
        captureJob = null
        liveFrames?.close()
        liveFrames = null
    }

    /**
     * End the turn cleanly (release or the 30 s cap): close the body so the uplink drains
     * and settle the phase. Idempotent, so the release and cap paths cannot double-run.
     */
    private fun finish() {
        if (finalized) return
        finalized = true
        stopCapture()
        if (uplinkOpened) {
            // The upload is in flight; its completion moves the phase back to Idle.
            _state.update { it.copy(phase = PushToTalkPhase.Transcribing) }
        } else {
            // Below the 200 ms minimum: a false trigger, dropped with no request.
            _state.update { it.copy(phase = PushToTalkPhase.Idle) }
        }
    }

    private fun openUplink(
        preRoll: List<ByteArray>,
        live: Channel<ByteArray>,
    ) {
        val body =
            flow {
                preRoll.forEach { emit(it) }
                for (frame in live) emit(frame)
            }
        uploadJob =
            viewModelScope.launch {
                runCatching { uploadClient.transcribe(body) }
                    .onSuccess { transcript ->
                        _state.update {
                            it.copy(phase = PushToTalkPhase.Idle, transcript = transcript.text, error = null)
                        }
                    }.onFailure { failure ->
                        if (failure is CancellationException) throw failure
                        // The uplink can fail mid-stream while the button is still held, so
                        // abort capture here rather than leaving the mic open and the phase
                        // to wedge at the 30 s cap.
                        finalized = true
                        stopCapture()
                        _state.update {
                            it.copy(phase = PushToTalkPhase.Idle, error = failure.message ?: UPLOAD_FAILED)
                        }
                    }
            }
    }

    private companion object {
        const val UPLOAD_FAILED = "The Mac could not transcribe that."
    }
}
