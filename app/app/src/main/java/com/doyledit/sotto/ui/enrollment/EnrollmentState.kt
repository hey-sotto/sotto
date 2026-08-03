// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import com.doyledit.sotto.voice.enroll.VoiceDistinctiveness
import com.doyledit.sotto.voice.oww.OwwDetector

/** Where the enrollment flow is: intro, capturing utterances, or the review of what it learned. */
enum class EnrollmentPhase {
    /** Explanation and the start button (which asks for the microphone if it is not granted). */
    Intro,

    /** Capturing "Hey Sotto" utterances, the live graph scrolling. */
    Listening,

    /** The recommended threshold and the voice-match choice, with accept or redo. */
    Complete,
}

/** How many enrollment utterances are asked for. Above the calibration's 3-sample minimum. */
const val DEFAULT_TARGET: Int = 5

/** The most recent scores kept for the scrolling graph (~10 s of 80 ms hops). */
const val MAX_TRACE: Int = 120

/**
 * The fast-changing graph data, ~10 per second, kept out of [EnrollmentUiState] and in its own
 * flow so a new score does not recompose the whole enrollment screen every 100 ms. The graph reads
 * it in the draw phase, so a score only redraws the trace rather than recomposing the tree (which
 * dropped a frame per cycle and read as a stepping line). `seq` increments per score so the graph
 * can tell a fresh sample from a redraw and anchor its scroll to it.
 *
 * Arguments:
 *     trace: The recent per-hop scores, oldest first (each in [0, 1]).
 *     liveScore: The latest score (the graph's leading edge and colour).
 *     seq: A monotonic counter, one per score.
 */
data class GraphFrame(
    val trace: List<Float> = emptyList(),
    val liveScore: Float = 0f,
    val seq: Int = 0,
)

/**
 * The immutable enrollment state (the MVI shape from CLAUDE.md). One [kotlinx.coroutines.flow.StateFlow]
 * drives the whole screen; one-shot actions travel on the effects channel.
 *
 * Arguments:
 *     phase: Which part of the flow is on screen.
 *     micGranted: Whether `RECORD_AUDIO` is held, so the intro asks for it when it is not.
 *     advanced: Whether the manual-threshold slider is shown instead of the guided capture.
 *     captured: How many utterances have been captured this run.
 *     target: How many are asked for before calibrating.
 *     trace: The recent per-hop scores, oldest first, for the scrolling graph.
 *     liveScore: The latest per-hop score (the graph's leading edge).
 *     active: Whether a spoken utterance is in progress right now.
 *     flashAt: When the last utterance was captured, for the graph's teal flash; null if none.
 *     recommendedThreshold: The threshold the captured peaks calibrate to.
 *     manualThreshold: The advanced slider's value.
 *     voiceMatchAvailable: Whether any utterance produced a speaker embedding (a model is staged).
 *     voiceMatchEnabled: Whether the owner wants the voice-match gate on (default on once enrolled).
 *     distinctiveness: How distinct the enrolled voice is from the reference voices, or null.
 *     error: A capture or model failure, shown in place of the graph.
 */
data class EnrollmentUiState(
    val phase: EnrollmentPhase = EnrollmentPhase.Intro,
    val micGranted: Boolean = true,
    val advanced: Boolean = false,
    val captured: Int = 0,
    val target: Int = DEFAULT_TARGET,
    val trace: List<Float> = emptyList(),
    val liveScore: Float = 0f,
    val active: Boolean = false,
    val flashAt: Long? = null,
    val recommendedThreshold: Float = OwwDetector.DEFAULT_THRESHOLD,
    val manualThreshold: Float = OwwDetector.DEFAULT_THRESHOLD,
    val voiceMatchAvailable: Boolean = false,
    val voiceMatchEnabled: Boolean = true,
    val distinctiveness: VoiceDistinctiveness? = null,
    val error: String? = null,
) {
    /** The threshold drawn on the graph and saved on accept: the slider's in advanced mode. */
    val activeThreshold: Float
        get() = if (advanced) manualThreshold else recommendedThreshold

    /** Whether the accept action may fire: any time in advanced mode, else once capture is done. */
    val canSave: Boolean
        get() = advanced && phase == EnrollmentPhase.Listening || phase == EnrollmentPhase.Complete
}

/** The one-shot effects the screen acts on (CLAUDE.md: effects, not state). */
sealed interface EnrollmentEffect {
    /** Ask for the microphone permission; the screen launches the system dialog. */
    data object RequestMicPermission : EnrollmentEffect

    /**
     * The threshold (and voice-match choice) was persisted. The screen re-arms the wake-word
     * service so the new value takes effect, then leaves.
     *
     * Arguments:
     *     wakeWordEnabled: Whether the wake word is now on, so the screen starts the service.
     */
    data class Applied(val wakeWordEnabled: Boolean) : EnrollmentEffect
}
