// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.models

import com.doyledit.sotto.models.ModelPickerRow

/**
 * What one picker row draws and does, decided off the composable so the rules are tested on
 * the JVM. The Mac app's Models pane follows the same rules.
 *
 * @property selectable whether a tap asks the Mac to switch to this model: only an installed
 *     model that is not already in use, and only while no other switch is running.
 * @property showsRecommendedLabel whether the separate `Recommended` label is drawn. The
 *     recommended model's own verdict line already reads `Recommended`, so the label is
 *     dropped then rather than saying it twice.
 * @property showsInUse whether the `In use` mark is drawn. It follows [ModelPickerRow.inUse]
 *     alone, so a model in use that is not installed still carries it beside its download.
 * @property showsDownload whether the row offers a download (any model not installed).
 * @property isSwitching whether this is the model a pending switch is waiting on.
 */
internal data class ModelRowPresentation(
    val selectable: Boolean,
    val showsRecommendedLabel: Boolean,
    val showsInUse: Boolean,
    val showsDownload: Boolean,
    val isSwitching: Boolean,
) {
    companion object {
        private const val RECOMMENDED_VERDICT = "recommended"

        /**
         * Decide how [row] is drawn.
         *
         * @param row the model the row stands for.
         * @param switchingTo the tag a pending switch is waiting on, or null.
         */
        fun of(
            row: ModelPickerRow,
            switchingTo: String?,
        ): ModelRowPresentation =
            ModelRowPresentation(
                selectable = row.isInstalled && !row.inUse && switchingTo == null,
                showsRecommendedLabel = row.isRecommended && row.evaluation?.verdict != RECOMMENDED_VERDICT,
                showsInUse = row.inUse,
                showsDownload = !row.isInstalled,
                isSwitching = row.tag == switchingTo,
            )
    }
}
