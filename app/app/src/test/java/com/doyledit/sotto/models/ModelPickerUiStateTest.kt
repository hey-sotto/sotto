// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The derived state the picker sheet and the composer badge render: the chip label (the
 * model Sotto is using, never a routing placeholder), the rows (recommended first, then a
 * model in use that is not installed, then the installed others), each row's verdict line,
 * and a download's completed fraction. The sheet is a pure function of these, so they carry
 * the display logic and the assertions.
 */
class ModelPickerUiStateTest {
    @Test
    fun recommendedRowOffersDownloadWhenNotInstalled() {
        val state =
            ModelPickerUiState(
                installed = listOf(InstalledModel("b"), InstalledModel("a")),
                activeModel = "a",
                recommended = "r",
            )

        assertEquals(listOf("r", "a", "b"), state.rows.map { it.tag })
        assertFalse(state.rows[0].isInstalled)
        assertTrue(state.rows[0].isRecommended)
        assertEquals("Not installed", state.rows[0].verdictLine)
        assertTrue(state.rows.first { it.tag == "a" }.inUse)
        assertFalse(state.rows.first { it.tag == "b" }.inUse)
    }

    @Test
    fun anActiveModelThatIsNotInstalledStillHasARow() {
        // The server can name a model in use that is not on the mini (removed, or never
        // pulled). It is listed after the recommended row so the chip never names a model
        // no row accounts for.
        val state =
            ModelPickerUiState(
                installed = listOf(InstalledModel("a")),
                activeModel = "gone",
                recommended = "r",
            )

        assertEquals(listOf("r", "gone", "a"), state.rows.map { it.tag })
        val gone = state.rows.first { it.tag == "gone" }
        assertTrue(gone.inUse)
        assertFalse(gone.isInstalled)
        assertFalse(gone.isRecommended)
        assertEquals("Not installed", gone.verdictLine)
    }

    @Test
    fun anUnevaluatedModelReadsNotEvaluated() {
        val state =
            ModelPickerUiState(
                installed = listOf(InstalledModel("a")),
                activeModel = "a",
                recommended = "a",
            )

        val row = state.rows.single()
        assertNull(row.evaluation)
        assertEquals("Not evaluated", row.verdictLine)
    }

    @Test
    fun anEvaluatedModelReadsTheServersSummary() {
        val evaluation = ModelEvaluation("weaker", "Usable, weaker than the recommended model")
        val state =
            ModelPickerUiState(
                installed = listOf(InstalledModel("r"), InstalledModel("w", evaluation = evaluation)),
                activeModel = "r",
                recommended = "r",
            )

        val row = state.rows.first { it.tag == "w" }
        assertEquals(evaluation, row.evaluation)
        assertEquals("Usable, weaker than the recommended model", row.verdictLine)
    }

    @Test
    fun anInstalledRecommendedModelIsNotDuplicated() {
        val state =
            ModelPickerUiState(
                installed = listOf(InstalledModel("a"), InstalledModel("r")),
                activeModel = "r",
                recommended = "r",
            )

        assertEquals(listOf("r", "a"), state.rows.map { it.tag })
        assertEquals(1, state.rows.count { it.tag == "r" })
        assertTrue(state.rows[0].isInstalled)
        assertTrue(state.rows[0].inUse)
    }

    @Test
    fun rowsCarryResidency() {
        val state =
            ModelPickerUiState(
                installed = listOf(InstalledModel("a"), InstalledModel("b")),
                activeModel = "a",
                recommended = "a",
                loaded = setOf("a"),
            )

        assertTrue(state.rows.first { it.tag == "a" }.isLoaded)
        assertFalse(state.rows.first { it.tag == "b" }.isLoaded)
    }

    @Test
    fun beforeTheFirstLoadThereAreNoRows() {
        assertTrue(ModelPickerUiState().rows.isEmpty())
    }

    @Test
    fun theLabelNeverSaysAuto() {
        assertEquals("…", ModelPickerUiState().activeLabel)
        assertEquals("gemma4:26b-mlx", ModelPickerUiState(activeModel = "gemma4:26b-mlx").activeLabel)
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
