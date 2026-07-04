// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

/**
 * Unit tests for [EndpointingConfig], the tunable thresholds behind natural turns. These
 * pin the defaults and derived frame counts to docs/specs/audio.md section 4 and the
 * `endpointing` block of docs/specs/audio-contract.json, and assert the constructor
 * guards the contract's 300 to 1200 ms trailing-silence range.
 */
class EndpointingConfigTest {
    @Test
    fun defaultsMatchTheContract() {
        val config = EndpointingConfig()

        assertEquals(600, config.trailingSilenceMs)
        assertEquals(300, config.preRollMs)
        assertEquals(200, config.minSpeechMs)
        assertEquals(30_000, config.maxUtteranceMs)
    }

    @Test
    fun derivedFrameCountsFloorToWholeFrames() {
        val config = EndpointingConfig()

        assertEquals(30, config.trailingSilenceFrames)
        assertEquals(15, config.preRollFrames)
        assertEquals(10, config.minSpeechFrames)
        assertEquals(1_500, config.maxUtteranceFrames)
        assertEquals(6, config.bargeInOnsetFrames)
    }

    @Test
    fun clampSnapsRequestsIntoTheContractRange() {
        assertEquals(300, EndpointingConfig.clampTrailingSilenceMs(100))
        assertEquals(1_200, EndpointingConfig.clampTrailingSilenceMs(5_000))
        assertEquals(450, EndpointingConfig.clampTrailingSilenceMs(450))
    }

    @Test
    fun trailingSilenceBelowRangeIsRejected() {
        assertThrows(IllegalArgumentException::class.java) {
            EndpointingConfig(trailingSilenceMs = 200)
        }
    }

    @Test
    fun trailingSilenceAboveRangeIsRejected() {
        assertThrows(IllegalArgumentException::class.java) {
            EndpointingConfig(trailingSilenceMs = 1_500)
        }
    }
}
