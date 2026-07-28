// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The derived state the picker sheet and the composer badge render: the chip label
 * (the active tag, or "Auto" when tier routing is on) and a download's completed
 * fraction. The sheet is a pure function of these, so they carry the display logic and
 * the assertions.
 */
class ModelPickerUiStateTest {
    @Test
    fun activeLabelIsTheTagWhenOneIsPinned() {
        assertEquals("gemma4:26b", ModelPickerUiState(activeModel = "gemma4:26b").activeLabel)
    }

    @Test
    fun activeLabelIsAutoWhenTierRoutingIsOn() {
        assertEquals(ModelPickerUiState.AUTO_LABEL, ModelPickerUiState().activeLabel)
    }

    @Test
    fun isLoadedReportsResidency() {
        val state = ModelPickerUiState(loaded = setOf("gemma4:26b"))

        assertTrue(state.isLoaded("gemma4:26b"))
        assertFalse(state.isLoaded("gemma4:31b"))
    }

    @Test
    fun fractionIsTheCompletedShareOfTheTotal() {
        assertEquals(0.25f, DownloadUiState("x", completed = 25, total = 100).fraction!!, 0.001f)
    }

    @Test
    fun fractionIsNullWhileTheTotalIsUnknown() {
        // Ollama's first progress lines (manifest, digest) carry no total; the row stays
        // indeterminate rather than reporting a bogus 0 percent.
        assertNull(DownloadUiState("x", completed = 0, total = null).fraction)
        assertNull(DownloadUiState("x", completed = 0, total = 0).fraction)
    }

    @Test
    fun fractionIsClampedWhenTheBackendOverreports() {
        assertEquals(1f, DownloadUiState("x", completed = 120, total = 100).fraction!!, 0.001f)
    }
}
