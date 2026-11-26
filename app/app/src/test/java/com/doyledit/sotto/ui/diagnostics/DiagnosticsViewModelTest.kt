// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.diagnostics

import app.cash.turbine.test
import com.doyledit.sotto.diagnostics.DiagnosticsEvent
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.WakeEvent
import com.doyledit.sotto.diagnostics.WakeKind
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** The diagnostics screen's state holder (issue #464, Task 5). */
@OptIn(ExperimentalCoroutinesApi::class)
class DiagnosticsViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() = Dispatchers.setMain(dispatcher)

    @After
    fun tearDown() = Dispatchers.resetMain()

    private class FakeLog(initial: List<DiagnosticsEvent> = emptyList()) : DiagnosticsLog {
        val events = initial.toMutableList()
        override val enabled = MutableStateFlow(true) as StateFlow<Boolean>
        var clearCalls = 0
        var lastEnabled: Boolean? = null

        override fun record(event: DiagnosticsEvent) {
            events += event
        }

        override fun setEnabled(on: Boolean) {
            lastEnabled = on
            (enabled as MutableStateFlow).value = on
        }

        override suspend fun snapshot() = events.toList()

        override suspend fun clear() {
            clearCalls++
            events.clear()
        }

        var export = "exported"

        override suspend fun exportText() = export
    }

    private fun wake(at: Long) = WakeEvent(at, WakeKind.NEAR_MISS, 0.2f, 0.3f, null)

    private fun vm(log: FakeLog) = DiagnosticsViewModel(log) { 10_000L }

    @Test
    fun theListIsNewestFirstWithAKeyPerEventEvenForEqualTimestamps() =
        runTest(dispatcher) {
            val model = vm(FakeLog(listOf(wake(1), wake(5), wake(5), wake(3))))
            advanceUntilIdle()
            val rows = model.state.value.rows
            assertEquals(listOf(5L, 5L, 3L, 1L), rows.map { it.event.atMillis })
            assertEquals(rows.size, rows.map { it.key }.toSet().size)
        }

    @Test
    fun theRenderedListIsCappedToTheNewest200AndSaysHowManyAreHidden() =
        runTest(dispatcher) {
            val model = vm(FakeLog((1L..250L).map { wake(it) }))
            advanceUntilIdle()
            val state = model.state.value
            assertEquals(200, state.rows.size)
            assertEquals(250L, state.rows.first().event.atMillis)
            assertEquals(51L, state.rows.last().event.atMillis)
            assertEquals(50, state.hiddenCount)
        }

    @Test
    fun theSwitchCallsSetEnabledAndFollowsTheLog() =
        runTest(dispatcher) {
            val log = FakeLog(listOf(wake(1)))
            val model = vm(log)
            advanceUntilIdle()
            model.setEnabled(false)
            model.refresh()
            advanceUntilIdle()
            assertEquals(false, log.lastEnabled)
            assertFalse(model.state.value.enabled)
            // Pausing keeps what is already logged.
            assertEquals(0, log.clearCalls)
            assertEquals(1, model.state.value.rows.size)
        }

    @Test
    fun clearAsksFirstThenClearsOnConfirm() =
        runTest(dispatcher) {
            val log = FakeLog(listOf(wake(1)))
            val model = vm(log)
            advanceUntilIdle()
            model.askClear()
            assertTrue(model.state.value.confirmingClear)
            assertEquals(0, log.clearCalls)
            model.dismissClear()
            assertFalse(model.state.value.confirmingClear)
            model.askClear()
            model.confirmClear()
            advanceUntilIdle()
            assertEquals(1, log.clearCalls)
            assertFalse(model.state.value.confirmingClear)
            assertTrue(model.state.value.rows.isEmpty())
        }

    @Test
    fun exportAsksForAFileThenWritesTheLogText() =
        runTest(dispatcher) {
            val model = vm(FakeLog(listOf(wake(1))))
            advanceUntilIdle()
            model.effects.test {
                model.export()
                assertEquals(DiagnosticsEffect.ChooseExportFile(DiagnosticsViewModel.EXPORT_FILE_NAME), awaitItem())
            }
            var written: String? = null
            model.writeExport { text ->
                written = text
                true
            }
            advanceUntilIdle()
            assertEquals("exported", written)
            assertEquals(ExportNotice.SAVED, model.state.value.notice)
        }

    @Test
    fun aFailedWriteIsReportedAndABackedOutPickerReportsNothing() =
        runTest(dispatcher) {
            val model = vm(FakeLog())
            advanceUntilIdle()
            model.writeExport { false }
            advanceUntilIdle()
            assertEquals(ExportNotice.SAVE_FAILED, model.state.value.notice)
            model.export()
            advanceUntilIdle()
            assertEquals(null, model.state.value.notice)
            model.exportCancelled()
            assertEquals(null, model.state.value.notice)
            assertFalse(model.state.value.exporting)
        }

    @Test
    fun aSecondTapOnExportWhileOneIsWaitingOpensNoSecondPicker() =
        runTest(dispatcher) {
            val model = vm(FakeLog())
            advanceUntilIdle()
            model.effects.test {
                model.export()
                model.export()
                advanceUntilIdle()
                assertEquals(DiagnosticsEffect.ChooseExportFile(DiagnosticsViewModel.EXPORT_FILE_NAME), awaitItem())
                expectNoEvents()
            }
            assertTrue(model.state.value.exporting)
            model.exportCancelled()
            assertFalse(model.state.value.exporting)
        }

    @Test
    fun noFilePickerIsReportedAndFreesTheButton() =
        runTest(dispatcher) {
            val model = vm(FakeLog())
            advanceUntilIdle()
            model.export()
            advanceUntilIdle()
            model.noFilePicker()
            assertEquals(ExportNotice.NO_FILE_PICKER, model.state.value.notice)
            assertFalse(model.state.value.exporting)
        }

    @Test
    fun theWrittenTextIsTheLogsOwnExportText() =
        runTest(dispatcher) {
            val log = FakeLog()
            val model = vm(log)
            advanceUntilIdle()
            model.export()
            advanceUntilIdle()
            log.export = "changed after export asked"
            var written: String? = null
            model.writeExport {
                written = it
                true
            }
            advanceUntilIdle()
            // The text held at Export time is what is written, not a later rebuild.
            assertEquals("exported", written)
        }
}
