// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import com.doyledit.sotto.diagnostics.FakeDeviceContext
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.EmptyCoroutineContext

/**
 * Unit tests for [ProbingLinkStatusSource], the real chat link-status source: it turns
 * reachability probes against the paired Mac into [LinkStatus] and owns the reconnect
 * schedule the chat plane shows (docs/specs/transport.md section 2.6).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ProbingLinkStatusSourceTest {
    private val dispatcher = StandardTestDispatcher()

    /** A probe whose answers are scripted, the last answer repeating forever after. */
    private class ScriptedProbe(private vararg val answers: Boolean) : LinkProbe {
        val calls = AtomicInteger(0)

        override suspend fun reachable(): Boolean {
            val index = calls.getAndIncrement()
            return answers[minOf(index, answers.lastIndex)]
        }
    }

    /**
     * A source whose probe loop stays on the test scheduler. Production hands the loop
     * [kotlinx.coroutines.Dispatchers.IO] (it reads the pairing state from disk and opens
     * sockets); an empty context leaves it in the collector's, so virtual time drives it.
     */
    private fun source(
        probe: LinkProbe,
        paired: () -> Boolean = { true },
        baseRetryDelayMillis: Long = ProbingLinkStatusSource.DEFAULT_BASE_RETRY_DELAY_MILLIS,
        maxRetryDelayMillis: Long = ProbingLinkStatusSource.DEFAULT_MAX_RETRY_DELAY_MILLIS,
        probeTimeoutMillis: Long = ProbingLinkStatusSource.DEFAULT_PROBE_TIMEOUT_MILLIS,
    ) = ProbingLinkStatusSource(
        probe = probe,
        paired = paired,
        baseRetryDelayMillis = baseRetryDelayMillis,
        maxRetryDelayMillis = maxRetryDelayMillis,
        probeTimeoutMillis = probeTimeoutMillis,
        probeContext = EmptyCoroutineContext,
    )

    @Test
    fun reportsOnlineWhenTheFirstProbeReachesTheMac() =
        runTest(dispatcher) {
            val source = source(ScriptedProbe(true))
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceUntilIdle()
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Online), seen)
        }

    @Test
    fun reportsOfflineWhenTheProbeCannotReachTheMac() =
        runTest(dispatcher) {
            val source = source(ScriptedProbe(false))
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Offline), seen)
        }

    @Test
    fun aThrowingProbeCountsAsOfflineRatherThanEndingTheFlow() =
        runTest(dispatcher) {
            val source = source({ error("the sidecar socket is gone") })
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Offline), seen)
        }

    @Test
    fun aProbeThatNeverAnswersTimesOutRatherThanWedgingTheStatus() =
        runTest(dispatcher) {
            // A half-open link (tunnel up, far side silent) blocks the probe forever. With
            // no deadline the flow would never emit again and the UI would freeze.
            val source = source({ awaitCancellation() }, probeTimeoutMillis = 5_000)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            assertEquals(listOf(LinkStatus.Connecting), seen)

            advanceTimeBy(5_000)
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Offline), seen)
        }

    @Test
    fun retriesWhileOfflineWithABackoffThatRecoversToOnline() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(false, false, true)
            val source = source(probe, baseRetryDelayMillis = 1_000, maxRetryDelayMillis = 8_000)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Offline), seen)

            // First retry after the base delay, second after it doubled.
            advanceTimeBy(1_000)
            assertEquals(2, probe.calls.get())
            advanceTimeBy(2_000)
            job.cancel()

            assertEquals(3, probe.calls.get())
            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Offline, LinkStatus.Online), seen)
        }

    @Test
    fun theOfflineBackoffIsCappedAtTheCeiling() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(false)
            val source = source(probe, baseRetryDelayMillis = 1_000, maxRetryDelayMillis = 2_000)

            val job = launch { source.status().collect {} }
            advanceTimeBy(1)
            // 1 s, then 2 s, then the ceiling holds at 2 s for every further retry.
            advanceTimeBy(1_000)
            advanceTimeBy(2_000)
            advanceTimeBy(2_000)
            job.cancel()

            assertEquals(4, probe.calls.get())
        }

    @Test
    fun anOnlineLinkIsNotRepolled() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(true)
            val source = source(probe, baseRetryDelayMillis = 1_000)

            val job = launch { source.status().collect {} }
            advanceTimeBy(1)
            advanceTimeBy(600_000)
            job.cancel()

            assertEquals("an online link costs no radio until something says it moved", 1, probe.calls.get())
        }

    @Test
    fun recheckRepollsAnOnlineLinkAndReportsTheDrop() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(true, false)
            val source = source(probe)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Online), seen)

            source.recheck()
            advanceTimeBy(1)
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Online, LinkStatus.Offline), seen)
        }

    @Test
    fun recheckShortCircuitsTheOfflineBackoff() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(false, true)
            val source = source(probe, baseRetryDelayMillis = 60_000)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Offline), seen)

            source.recheck()
            advanceTimeBy(1)
            job.cancel()

            assertTrue("the user's retry does not wait out the backoff", seen.contains(LinkStatus.Online))
        }

    @Test
    fun aRecheckDoesNotAdvanceTheBackoffItSkipped() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(false)
            val source = source(probe, baseRetryDelayMillis = 1_000, maxRetryDelayMillis = 60_000)

            val job = launch { source.status().collect {} }
            advanceTimeBy(1)
            // Three impatient rechecks in a row must not push the automatic retry out to
            // 8 s: the waits they cut short never elapsed, so the ladder stays where it was.
            repeat(3) {
                source.recheck()
                advanceTimeBy(1)
            }
            assertEquals(4, probe.calls.get())

            advanceTimeBy(1_000)
            job.cancel()

            assertEquals("the automatic retry still fires on the base delay", 5, probe.calls.get())
        }

    @Test
    fun anUnpairedPhoneStaysOptimisticAndIsNeverProbed() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(false)
            val source = source(probe, paired = { false }, baseRetryDelayMillis = 1_000)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(10_000)
            job.cancel()

            assertEquals("no Mac to dial means nothing to probe", 0, probe.calls.get())
            assertEquals("mid-setup is not off-network, so sending is not gated", listOf(LinkStatus.Connecting), seen)
        }

    @Test
    fun anUnpairedPhoneBacksOffItsPairingCheckToo() =
        runTest(dispatcher) {
            var reads = 0
            val source =
                source(
                    ScriptedProbe(true),
                    paired = {
                        reads++
                        false
                    },
                    baseRetryDelayMillis = 1_000,
                    maxRetryDelayMillis = 4_000,
                )

            val job = launch { source.status().collect {} }
            advanceTimeBy(1)
            // 1 s, 2 s, then the ceiling: four reads over seven seconds, not one a second
            // forever on a phone that is only waiting for the user to finish pairing.
            advanceTimeBy(1_000)
            advanceTimeBy(2_000)
            advanceTimeBy(4_000)
            job.cancel()

            assertEquals(4, reads)
        }

    @Test
    fun pairingMidSessionIsPickedUpWithoutARelaunch() =
        runTest(dispatcher) {
            var paired = false
            val probe = ScriptedProbe(true)
            val source = source(probe, paired = { paired }, baseRetryDelayMillis = 1_000)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            assertEquals(listOf(LinkStatus.Connecting), seen)

            paired = true
            advanceTimeBy(1_000)
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Online), seen)
        }

    @Test
    fun anUnchangedStatusIsNotReEmitted() =
        runTest(dispatcher) {
            val probe = ScriptedProbe(true)
            val source = source(probe)
            val seen = mutableListOf<LinkStatus>()

            val job = launch { source.status().toList(seen) }
            advanceTimeBy(1)
            source.recheck()
            advanceTimeBy(1)
            source.recheck()
            advanceTimeBy(1)
            job.cancel()

            assertEquals(listOf(LinkStatus.Connecting, LinkStatus.Online), seen)
        }

    private fun recordingSource(
        probe: LinkProbe,
        log: RecordingDiagnosticsLog,
        paired: () -> Boolean = { true },
    ) = ProbingLinkStatusSource(
        probe = probe,
        paired = paired,
        probeContext = EmptyCoroutineContext,
        diagnostics = log,
        deviceContext = FakeDeviceContext,
        clock = { dispatcher.scheduler.currentTime },
    )

    @Test
    fun threeFailedProbesThenASuccessRecordOneCollapsedFailureAndOneOk() =
        runTest(dispatcher) {
            val log = RecordingDiagnosticsLog()
            backgroundScope.launch { recordingSource(ScriptedProbe(false, false, false, true), log).status().toList() }

            advanceTimeBy(60_000)
            advanceUntilIdle()

            assertEquals(2, log.links.size)
            assertEquals(LinkPlane.PROBE, log.links[0].plane)
            assertEquals(false, log.links[0].ok)
            assertEquals(3, log.links[0].repeats)
            assertEquals(true, log.links[1].ok)
        }

    @Test
    fun aProbeThatTimesOutIsRecordedAsATimeout() =
        runTest(dispatcher) {
            val log = RecordingDiagnosticsLog()
            val hang = LinkProbe { awaitCancellation() }
            backgroundScope.launch { recordingSource(hang, log).status().toList() }

            advanceTimeBy(ProbingLinkStatusSource.DEFAULT_PROBE_TIMEOUT_MILLIS + 1)
            runCurrent()
            // The streak is written when it ends or after five minutes; end it by letting the source retry.
            advanceTimeBy(8 * 60_000)
            runCurrent()

            assertTrue(log.links.isNotEmpty())
            assertEquals(LinkFailure.TIMEOUT, log.links.first().failure)
        }

    @Test
    fun aLongOutageIsVisibleBeforeItEnds() =
        runTest(dispatcher) {
            val log = RecordingDiagnosticsLog()
            backgroundScope.launch { recordingSource(ScriptedProbe(false), log).status().toList() }

            advanceTimeBy(11 * 60_000)
            runCurrent()

            assertTrue("a streak of failures is flushed after five minutes", log.links.isNotEmpty())
            assertTrue(log.links.all { !it.ok && it.failure == LinkFailure.OTHER })
        }

    @Test
    fun anUnpairedPhoneRecordsNothing() =
        runTest(dispatcher) {
            val log = RecordingDiagnosticsLog()
            val probe = ScriptedProbe(false)
            backgroundScope.launch { recordingSource(probe, log, paired = { false }).status().toList() }

            advanceTimeBy(11 * 60_000)
            runCurrent()

            assertTrue(log.events.isEmpty())
            assertEquals(0, probe.calls.get())
        }
}
