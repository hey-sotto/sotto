// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * A generated marker arrives as tokens, so it can straddle two fragments. Stripping each
 * fragment in isolation would let the halves through, which is exactly the case that
 * reaches the transcript and, in voice mode, the speech synthesizer.
 */
class TurnMarkerFilterTest {
    @Test
    fun passesOrdinaryTextStraightThrough() {
        val filter = TurnMarkerFilter()

        assertEquals("Half ", filter.push("Half "))
        assertEquals("past two.", filter.push("past two."))
        assertEquals("", filter.flush())
    }

    @Test
    fun stripsAMarkerContainedInOneFragment() {
        val filter = TurnMarkerFilter()

        assertEquals("Done", filter.push("Done<end_of_turn>"))
        assertEquals("", filter.flush())
    }

    @Test
    fun stripsAMarkerSplitAcrossFragments() {
        val filter = TurnMarkerFilter()

        assertEquals("Done", filter.push("Done<end_of"))
        assertEquals("", filter.push("_turn>"))
        assertEquals("", filter.flush())
    }

    @Test
    fun releasesHeldTextThatTurnedOutNotToBeAMarker() {
        val filter = TurnMarkerFilter()

        assertEquals("a", filter.push("a<"))
        assertEquals("<x", filter.push("x"))
    }

    @Test
    fun flushReleasesAPartialMarkerThatNeverCompleted() {
        val filter = TurnMarkerFilter()

        assertEquals("keep", filter.push("keep<eo"))
        assertEquals("<eo", filter.flush())
    }
}
