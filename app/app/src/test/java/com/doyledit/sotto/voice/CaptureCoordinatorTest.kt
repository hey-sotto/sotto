// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/** What [OnDeviceDictation.start], `stop` and `cancel` publish, through the coordinator they call. */
class CaptureCoordinatorTest {
    private val state = MutableStateFlow(DictationState())
    private val launched = mutableListOf<CaptureLedger.Capture>()
    private var capturing = false

    // Runs once when the capture thread flags the mic as wanted, to land a stop in that window.
    private var duringHandOff: () -> Unit = {}

    private val coordinator =
        CaptureCoordinator(
            state,
            setCapturing = {
                capturing = it
                if (it) duringHandOff().also { duringHandOff = {} }
            },
            launch = { launched += it },
        )

    private fun aCaptureCancelledAndStillUnwinding(): CaptureLedger.Capture {
        coordinator.start(ready = true)
        val dying = launched.single()
        coordinator.cancel()
        return dying
    }

    @Test
    fun aStopThatDropsADeferredStartSettlesTheListeningState() {
        val dying = aCaptureCancelledAndStillUnwinding()
        coordinator.start(ready = true)
        assertEquals(true, state.value.isListening)

        coordinator.stop()
        coordinator.ended(dying)

        assertFalse("no phantom listening UI", state.value.isListening)
        assertFalse(state.value.capturing)
        assertEquals("no fresh capture begins", 1, launched.size)
        assertFalse(capturing)
    }

    @Test
    fun aStopThatLandsAsTheDeferredStartIsBeingHandedOverLeavesNoHotMic() {
        val dying = aCaptureCancelledAndStillUnwinding()
        coordinator.start(ready = true)
        // The capture thread has consumed the deferred start; the owner releases the button now.
        duringHandOff = { coordinator.stop() }

        coordinator.ended(dying)

        assertEquals("the mic never opens for the dropped start", 1, launched.size)
        assertFalse(capturing)
        assertFalse(state.value.isListening)
    }

    @Test
    fun aDeferredStartWithNoStopBeginsAFreshCapture() {
        val dying = aCaptureCancelledAndStillUnwinding()
        coordinator.start(ready = true)

        coordinator.ended(dying)

        assertEquals(2, launched.size)
        assertEquals(true, capturing)
        assertEquals(true, state.value.isListening)
    }

    @Test
    fun aStartWhileTheModelsLoadBeginsWhenTheyLand() {
        coordinator.start(ready = false)
        assertEquals(0, launched.size)

        coordinator.modelsReady()

        assertEquals(1, launched.size)
    }

    @Test
    fun aStopAndAFreshPressInsideTheHandOffWindowLeaveTheEngineFree() {
        val dying = aCaptureCancelledAndStillUnwinding()
        coordinator.start(ready = true)
        // Push-to-talk released and pressed again between the hand-off and the mic opening.
        duringHandOff = {
            coordinator.stop()
            coordinator.start(ready = true)
        }

        coordinator.ended(dying)

        assertEquals("the queued press gets its own capture", 2, launched.size)
        assertEquals(true, capturing)
        assertEquals(true, state.value.isListening)

        // That capture ends; the engine must not be wedged for the next press.
        coordinator.ended(launched.last())
        coordinator.start(ready = true)
        assertEquals("a later start launches", 3, launched.size)
    }

    @Test
    fun aLaterStartLaunchesAfterAStopDroppedTheHandOff() {
        val dying = aCaptureCancelledAndStillUnwinding()
        coordinator.start(ready = true)
        duringHandOff = { coordinator.stop() }
        coordinator.ended(dying)

        coordinator.start(ready = true)

        assertEquals("the dropped hand-off must not hold the ledger", 2, launched.size)
    }
}
