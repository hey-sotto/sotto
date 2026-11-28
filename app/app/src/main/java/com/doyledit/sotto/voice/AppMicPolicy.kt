// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull

/**
 * What decides who holds the microphone, as one frame.
 *
 * Arguments:
 *     voiceModeActive: In-app voice mode is up.
 *     dictationListening: Something (the composer) is capturing.
 *     overlayActive: The wake overlay holds the mic.
 *     onScreen: The app is at least STARTED.
 */
internal data class AppMicInputs(
    val voiceModeActive: Boolean,
    val dictationListening: Boolean,
    val overlayActive: Boolean,
    val onScreen: Boolean,
)

/**
 * The mic handoff between the app's own capture and the always-on wake listener. The mic is
 * exclusive, so a side takes it only after the other's recorder has closed, and each wait is
 * bounded so a wedged recorder cannot hold it forever (it proceeds on expiry, as the overlay
 * handoff in [WakeWord] does).
 *
 * While the app is on screen and capturing, the listener is paused. While the app is off screen
 * (Home, lock) in-app voice mode's capture has been cancelled by the engine's ownership, so the
 * listener is given the mic back (once the voice recorder has closed, and only when the wake word
 * is armed). The overlay keeps the mic whenever it holds it.
 *
 * Arguments:
 *     pauseAndAwait: Pause the wake listener and suspend until its recorder is closed.
 *     resume: Let the wake listener capture again.
 *     armed: Whether the wake word is enabled and permitted; nothing resumes when it is not.
 *     mutex: Serializes handoffs with the overlay's, so two never interleave.
 *     timeoutMs: The bound on each wait for a recorder.
 */
internal class AppMicPolicy(
    private val pauseAndAwait: suspend () -> Unit,
    private val resume: () -> Unit,
    private val armed: () -> Boolean,
    private val mutex: Mutex = Mutex(),
    private val timeoutMs: Long = HANDOFF_TIMEOUT_MS,
) {
    /**
     * Settle the microphone for [inputs].
     *
     * Arguments:
     *     inputs: The current frame.
     *     awaitVoiceRecorderClosed: Suspends until the app's own recorder has closed.
     */
    suspend fun settle(
        inputs: AppMicInputs,
        awaitVoiceRecorderClosed: suspend () -> Unit,
    ) {
        mutex.withLock {
            val appWantsMic = inputs.onScreen && (inputs.voiceModeActive || inputs.dictationListening)
            when {
                inputs.overlayActive || appWantsMic -> withTimeoutOrNull(timeoutMs) { pauseAndAwait() }
                inputs.voiceModeActive -> {
                    // Voice mode is up but the app is away: its capture is gone, so the wake word
                    // gets the mic, after the voice recorder is really closed.
                    if (armed()) {
                        withTimeoutOrNull(timeoutMs) { awaitVoiceRecorderClosed() }
                        resume()
                    }
                }
                !inputs.onScreen -> {
                    // A composer capture was cancelled by the same ON_STOP; its recorder closes
                    // later, so wait for it before the listener reopens the mic.
                    withTimeoutOrNull(timeoutMs) { awaitVoiceRecorderClosed() }
                    resume()
                }
                else -> resume()
            }
        }
    }

    /**
     * Run before the app opens its recorder: take the mic from the wake listener and wait for its
     * recorder to close. The overlay already took it itself, so it skips this.
     *
     * Arguments:
     *     overlayActive: The overlay holds the mic.
     */
    suspend fun beforeCapture(overlayActive: Boolean) {
        if (overlayActive) return
        mutex.withLock { withTimeoutOrNull(timeoutMs) { pauseAndAwait() } }
    }

    private companion object {
        const val HANDOFF_TIMEOUT_MS = 2_000L
    }
}
