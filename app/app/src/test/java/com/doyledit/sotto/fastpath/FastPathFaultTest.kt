// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import com.doyledit.sotto.diagnostics.DiagnosticsText
import com.doyledit.sotto.diagnostics.DiagnosticsWords
import com.doyledit.sotto.diagnostics.FastPathFaultEvent
import com.doyledit.sotto.diagnostics.FastPathFaultStage
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A fast path that cannot run is recorded, never silent: the turn still goes to the Mac, one
 * content-free fault event is written and the log line holds the exception class only.
 */
class FastPathFaultTest {
    private val host = FakeFastPathHost()
    private val log = RecordingDiagnosticsLog()
    private val warnings = mutableListOf<String>()
    private val idle =
        FastPathScene(streaming = false, loadingChat = false, projectId = null, defaultProjectId = "p-default")

    private fun coordinator(matcher: Lazy<FastPathMatcher>) =
        FastPathCoordinator(
            matcher,
            lazyOf(FastPathFixture.replies),
            host,
            log,
            wallClock = { 5_000L },
            warn = { warnings += it },
        )

    private fun faults() = log.events.filterIsInstance<FastPathFaultEvent>()

    @Test
    fun a_matcher_that_cannot_be_built_records_one_fault_and_goes_to_the_mac() =
        runTest {
            val broken = lazy<FastPathMatcher> { throw IllegalArgumentException("secret words from the owner") }

            assertNull(coordinator(broken).plan("what time is it", idle))

            assertEquals(listOf(FastPathFaultEvent(5_000L, FastPathFaultStage.MATCHER)), faults())
            assertEquals(1, log.events.size)
        }

    @Test
    fun the_warning_names_the_exception_class_and_nothing_else() =
        runTest {
            val broken = lazy<FastPathMatcher> { throw IllegalArgumentException("what time is it") }
            val coordinator = coordinator(broken)

            coordinator.plan("what time is it", idle)
            coordinator.plan("what time is it", idle)

            assertEquals(listOf("quick commands fault at MATCHER: IllegalArgumentException"), warnings)
            assertTrue(warnings.none { "time" in it.substringAfter(":") && "what" in it })
        }

    @Test
    fun a_contact_read_that_throws_is_a_contacts_fault_and_the_turn_goes_to_the_mac() =
        runTest {
            host.contactFailure = IllegalStateException("Mom +1 555 0100")

            assertNull(coordinator(lazyOf(FastPathFixture.matcher)).plan("set a timer for five minutes", idle))

            assertEquals(listOf(FastPathFaultEvent(5_000L, FastPathFaultStage.CONTACTS)), faults())
            assertEquals(listOf("quick commands fault at CONTACTS: IllegalStateException"), warnings)
        }

    @Test
    fun a_working_matcher_records_no_fault() =
        runTest {
            assertTrue(coordinator(lazyOf(FastPathFixture.matcher)).plan("set a timer for five minutes", idle) != null)

            assertTrue(faults().isEmpty())
            assertTrue(warnings.isEmpty())
        }

    @Test
    fun a_fault_reads_as_words_and_as_one_export_line() {
        val event = FastPathFaultEvent(0L, FastPathFaultStage.MATCHER)

        assertEquals("Quick commands failed to run (matcher).", DiagnosticsWords.describe(event, spoken = false))
        assertEquals("1970-01-01T00:00:00Z fastpath_fault stage=MATCHER\n", DiagnosticsText.render(listOf(event)))
    }
}
