// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.diagnostics

import com.doyledit.sotto.diagnostics.DiagnosticsEvent
import com.doyledit.sotto.diagnostics.StageMillis
import com.doyledit.sotto.diagnostics.Summary

/** One row of the event list. The key is stable across refreshes, so list state follows the event. */
data class DiagnosticsRow(
    val key: String,
    val event: DiagnosticsEvent,
)

/** What happened to the last export, shown under the button. */
enum class ExportNotice { SAVED, SAVE_FAILED, NO_FILE_PICKER }

/** Everything the diagnostics screen draws. */
data class DiagnosticsUiState(
    val loaded: Boolean = false,
    val enabled: Boolean = true,
    val summary: Summary =
        Summary(0, null, 0, 0, StageMillis(null, null, null, null), StageMillis(null, null, null, null)),
    /** The newest rows first, at most [DiagnosticsViewModel.MAX_ROWS]. */
    val rows: List<DiagnosticsRow> = emptyList(),
    /** Events kept but not drawn. The export includes them. */
    val hiddenCount: Int = 0,
    val confirmingClear: Boolean = false,
    val notice: ExportNotice? = null,
    /** An export is waiting for the picker, so a second tap must not open another. */
    val exporting: Boolean = false,
) {
    /** True once loaded with nothing to show. */
    val isEmpty: Boolean get() = loaded && rows.isEmpty()
}

/** One-shot effects the screen carries out. */
sealed interface DiagnosticsEffect {
    /** Open the system file picker to create [fileName]; the text is written when a place is chosen. */
    data class ChooseExportFile(val fileName: String) : DiagnosticsEffect
}
