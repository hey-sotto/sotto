// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.models

import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Coral
import com.doyledit.sotto.ui.theme.Muted
import com.doyledit.sotto.ui.theme.Teal
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The verdict line's tint table, which the Mac app shares: a fit model reads teal, a weaker
 * one amber, an unfit one coral, and a model with no evaluation muted.
 */
class VerdictTintTest {
    @Test
    fun fitVerdictsAreTeal() {
        listOf("recommended", "comparable", "above").forEach { assertEquals(it, Teal, verdictTint(it)) }
    }

    @Test
    fun aWeakerModelIsAmber() {
        assertEquals(Amber, verdictTint("weaker"))
    }

    @Test
    fun unfitVerdictsAreCoral() {
        listOf("not_fit_safety", "not_fit_latency").forEach { assertEquals(it, Coral, verdictTint(it)) }
    }

    @Test
    fun noEvaluationIsMuted() {
        assertEquals(Muted, verdictTint(null))
    }
}
