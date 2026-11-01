// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Coral
import com.doyledit.sotto.ui.theme.Teal
import org.junit.Assert.assertEquals
import org.junit.Test

/** Each risk tier has its own dot colour (tools.md section 5) and always a word beside it. */
class RiskPresentationTest {
    @Test
    fun eachTierHasItsOwnColour() {
        assertEquals(Teal, riskColor(Risk.LOW))
        assertEquals(Amber, riskColor(Risk.MEDIUM))
        assertEquals(Coral, riskColor(Risk.HIGH))
        assertEquals(3, Risk.entries.map(::riskColor).toSet().size)
    }

    @Test
    fun eachTierNamesItselfInWords() {
        assertEquals("Low risk", riskTitle(Risk.LOW))
        assertEquals("Medium risk", riskTitle(Risk.MEDIUM))
        assertEquals("High risk", riskTitle(Risk.HIGH))
    }
}
