// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.models

import com.doyledit.sotto.models.ModelEvaluation
import com.doyledit.sotto.models.ModelPickerRow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The per-row rules the picker sheet draws from: what a tap does, which marks show, and when
 * the `Recommended` label would only repeat the verdict line.
 */
class ModelRowPresentationTest {
    private fun row(
        tag: String = "a",
        isRecommended: Boolean = false,
        isInstalled: Boolean = true,
        inUse: Boolean = false,
        evaluation: ModelEvaluation? = null,
    ) = ModelPickerRow(tag, isRecommended, isInstalled, inUse, isLoaded = false, evaluation = evaluation)

    @Test
    fun aModelInUseThatIsNotInstalledShowsInUseBesideItsDownload() {
        val presentation = ModelRowPresentation.of(row(isInstalled = false, inUse = true), switchingTo = null)

        assertTrue(presentation.showsInUse)
        assertTrue(presentation.showsDownload)
        assertFalse(presentation.selectable)
    }

    @Test
    fun anInstalledModelInUseShowsInUseAndIsNotSelectableAgain() {
        val presentation = ModelRowPresentation.of(row(inUse = true), switchingTo = null)

        assertTrue(presentation.showsInUse)
        assertFalse(presentation.showsDownload)
        assertFalse("re-picking the model in use sends nothing", presentation.selectable)
    }

    @Test
    fun anInstalledModelNotInUseIsSelectable() {
        val presentation = ModelRowPresentation.of(row(), switchingTo = null)

        assertTrue(presentation.selectable)
        assertFalse(presentation.showsInUse)
        assertFalse(presentation.showsDownload)
    }

    @Test
    fun anUninstalledRecommendedModelOffersADownloadAndCannotBeSelected() {
        val presentation = ModelRowPresentation.of(row(isRecommended = true, isInstalled = false), switchingTo = null)

        assertTrue(presentation.showsDownload)
        assertFalse(presentation.selectable)
        assertTrue(presentation.showsRecommendedLabel)
    }

    @Test
    fun theRecommendedLabelIsNotRepeatedWhenTheVerdictAlreadySaysIt() {
        val evaluated = row(isRecommended = true, evaluation = ModelEvaluation("recommended", "Recommended"))

        assertFalse(ModelRowPresentation.of(evaluated, switchingTo = null).showsRecommendedLabel)
        assertEquals("Recommended", evaluated.verdictLine)
    }

    @Test
    fun anUnevaluatedRecommendedModelKeepsItsLabel() {
        assertTrue(ModelRowPresentation.of(row(isRecommended = true), switchingTo = null).showsRecommendedLabel)
    }

    @Test
    fun aPendingSwitchMarksItsRowAndBlocksAnotherTap() {
        val target = ModelRowPresentation.of(row(tag = "b"), switchingTo = "b")
        val other = ModelRowPresentation.of(row(tag = "c"), switchingTo = "b")

        assertTrue(target.isSwitching)
        assertFalse(target.showsInUse)
        assertFalse(other.isSwitching)
        assertFalse(other.selectable)
    }
}
