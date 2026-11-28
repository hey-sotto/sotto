// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * The start, stop and cancel decisions of [OnDeviceDictation], kept apart from the recorder and
 * the models so the state they publish can be tested on the JVM.
 *
 * Arguments:
 *     state: The dictation state this coordinator settles.
 *     setCapturing: Sets the capture loop's run flag; a capture reads it to know when to stop.
 *     launch: Opens the recorder for a capture on its own coroutine.
 */
internal class CaptureCoordinator(
    private val state: MutableStateFlow<DictationState>,
    private val setCapturing: (Boolean) -> Unit,
    private val launch: (CaptureLedger.Capture) -> Unit,
) {
    /** Which capture is running and which may still publish. */
    val ledger = CaptureLedger()

    @Volatile private var startRequested = false

    /** Begin listening, now when the models are [ready], else when [modelsReady] is called. */
    fun start(ready: Boolean) {
        startRequested = true
        state.value = DictationState(isListening = true)
        if (ready) begin()
    }

    /** The models finished loading: begin the capture a start asked for. */
    fun modelsReady() {
        if (startRequested) begin()
    }

    /**
     * Finish the capture. A start that has not opened the mic yet is dropped instead, and nothing
     * will ever finish the "listening" it published, so the state is settled here: no phantom
     * listening UI, and the wake listener is no longer held off by it.
     */
    fun stop() {
        startRequested = false
        if (ledger.dropPending()) state.update { it.copy(isListening = false, capturing = false) }
        setCapturing(false)
    }

    /** Abandon the capture and clear the state. */
    fun cancel() {
        startRequested = false
        ledger.cancel()
        setCapturing(false)
        state.value = DictationState()
    }

    /** [capture] released the recorder: open the one a deferred start was waiting for. */
    fun ended(capture: CaptureLedger.Capture) {
        var next = ledger.end(capture)
        while (next != null) {
            setCapturing(true)
            if (ledger.launch(next)) {
                launch(next)
                return
            }
            // A stop got there first: no mic, and a start queued behind it gets its own turn.
            setCapturing(false)
            next = ledger.end(next)
        }
    }

    private fun begin() {
        if (ledger.request() != CaptureStart.BEGIN) return
        val capture = ledger.begin() ?: return
        setCapturing(true)
        launch(capture)
    }
}
