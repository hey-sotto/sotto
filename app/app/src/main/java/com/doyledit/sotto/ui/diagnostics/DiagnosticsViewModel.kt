// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.diagnostics

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.DiagnosticsSummary
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * The diagnostics screen's state holder (issue #464). It reads the log, never writes events, and
 * touches nothing but the phone's own log: no network, no other store.
 *
 * Arguments:
 *     log: The process-wide diagnostics log.
 *     clock: The wall clock in epoch milliseconds, for the 24-hour window.
 */
@Suppress("TooManyFunctions") // MVI intents: switch, clear dialog, export handshake, notice
class DiagnosticsViewModel(
    private val log: DiagnosticsLog,
    private val clock: () -> Long = System::currentTimeMillis,
) : ViewModel() {
    private val _state = MutableStateFlow(DiagnosticsUiState())

    /** What the screen draws. */
    val state: StateFlow<DiagnosticsUiState> = _state.asStateFlow()

    private val _effects = Channel<DiagnosticsEffect>(Channel.BUFFERED)

    /** One-shot effects for the screen. */
    val effects: Flow<DiagnosticsEffect> = _effects.receiveAsFlow()

    /** The export text waiting for the picker's answer; rebuilt if the process was recreated. */
    private var pendingExport: String? = null

    init {
        viewModelScope.launch { log.enabled.collect { on -> _state.update { it.copy(enabled = on) } } }
        refresh()
    }

    /** Re-read the log. The screen calls it each time it resumes, since the log has no change feed. */
    fun refresh() {
        viewModelScope.launch { load() }
    }

    private suspend fun load() {
        val events = log.snapshot()
        val seen = HashMap<Long, Int>()
        val rows =
            events
                .sortedByDescending { it.atMillis }
                .take(MAX_ROWS)
                .map { event ->
                    // Two events can share a millisecond; the count keeps their keys apart.
                    val n = seen.merge(event.atMillis, 1, Int::plus)
                    DiagnosticsRow("${event.atMillis}-$n", event)
                }
        _state.update {
            it.copy(
                loaded = true,
                summary = DiagnosticsSummary.of(events, clock()),
                rows = rows,
                hiddenCount = events.size - rows.size,
            )
        }
    }

    /** The on/off switch. Pausing keeps what is already logged. */
    fun setEnabled(on: Boolean) {
        log.setEnabled(on)
    }

    /** Ask before clearing. */
    fun askClear() = _state.update { it.copy(confirmingClear = true) }

    /** Back out of the clear dialog. */
    fun dismissClear() = _state.update { it.copy(confirmingClear = false) }

    /** Clear the log, then re-read it. */
    fun confirmClear() {
        _state.update { it.copy(confirmingClear = false) }
        viewModelScope.launch {
            log.clear()
            load()
        }
    }

    /** Export as text: ask the screen for a file, holding the text until a place is chosen. */
    fun export() {
        // Set before the launch, so a second tap in the same frame is already refused.
        if (_state.value.exporting) return
        _state.update { it.copy(exporting = true, notice = null) }
        viewModelScope.launch {
            pendingExport = log.exportText()
            _effects.send(DiagnosticsEffect.ChooseExportFile(EXPORT_FILE_NAME))
        }
    }

    /**
     * The picker returned a place. Write the text there and report the outcome.
     *
     * Arguments:
     *     writer: Writes the text to the chosen place and says whether it worked. It runs here, so
     *         the screen's lambda moves the work off the main thread itself.
     */
    fun writeExport(writer: suspend (String) -> Boolean) {
        viewModelScope.launch {
            // Rebuilt when the process was recreated while the picker was open.
            val text = pendingExport ?: log.exportText()
            pendingExport = null
            val saved = writer(text)
            _state.update {
                it.copy(exporting = false, notice = if (saved) ExportNotice.SAVED else ExportNotice.SAVE_FAILED)
            }
        }
    }

    /** The picker was backed out of: nothing was written, so nothing is reported. */
    fun exportCancelled() {
        pendingExport = null
        _state.update { it.copy(exporting = false) }
    }

    /** No file picker could take the request. */
    fun noFilePicker() {
        pendingExport = null
        _state.update { it.copy(exporting = false, notice = ExportNotice.NO_FILE_PICKER) }
    }

    companion object {
        /** The file name offered to the system picker. */
        const val EXPORT_FILE_NAME = "sotto-diagnostics.txt"

        /** Most rows drawn; the export carries every event. */
        const val MAX_ROWS = 200

        /** Build the screen's state holder over the process-wide log. */
        fun factory(context: Context): ViewModelProvider.Factory {
            val app = context.applicationContext
            return viewModelFactory { initializer { DiagnosticsViewModel(DiagnosticsLog.get(app)) } }
        }
    }
}
