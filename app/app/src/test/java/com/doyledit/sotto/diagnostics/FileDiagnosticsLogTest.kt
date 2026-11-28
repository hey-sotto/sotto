// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.settings.FakePreferenceBackend
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.CoroutineContext

/** The bounded, append-only, content-free phone log (issue #464, Task 1). */
@OptIn(ExperimentalCoroutinesApi::class)
class FileDiagnosticsLogTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val day = 24 * 3_600_000L
    private val context = DeviceContext(NetworkKind.WIFI, screenOn = true, dozing = false, batterySaver = false)

    private fun file(): File = File(tmp.root, "diagnostics.jsonl")

    private fun link(
        at: Long,
        repeats: Int = 1,
    ) = LinkEvent(
        atMillis = at,
        plane = LinkPlane.DATA,
        ok = false,
        failure = LinkFailure.TIMEOUT,
        httpStatus = null,
        durationMillis = 120L,
        repeats = repeats,
        context = context,
    )

    private fun wake(at: Long) = WakeEvent(at, WakeKind.NEAR_MISS, 0.2f, 0.3f, matchScore = null)

    private fun TestScope.log(
        prefs: FakePreferenceBackend = FakePreferenceBackend(),
        maxEvents: Int = 5_000,
        clock: () -> Long = { currentTime },
    ) = FileDiagnosticsLog(
        file = file(),
        prefs = prefs,
        scope = this,
        clock = clock,
        maxEvents = maxEvents,
    )

    @Test
    fun clearDoesItsFileWorkOnTheIoDispatcherNotTheCallersThread() =
        runTest {
            val dispatched = AtomicInteger()
            val counting =
                object : CoroutineDispatcher() {
                    override fun dispatch(
                        context: CoroutineContext,
                        block: Runnable,
                    ) {
                        dispatched.incrementAndGet()
                        Dispatchers.IO.dispatch(context, block)
                    }
                }
            val subject =
                FileDiagnosticsLog(
                    file = file(),
                    prefs = FakePreferenceBackend(),
                    scope = this,
                    clock = { currentTime },
                    ioDispatcher = counting,
                )
            subject.record(link(at = 1))
            subject.flush()
            val before = dispatched.get()

            subject.clear()

            assertTrue("clear must hop to the IO dispatcher", dispatched.get() > before)
            assertFalse(file().exists())
        }

    @Test
    fun anEventHeldFromBeforeAClearIsRefusedByItsGeneration() =
        runTest {
            val subject = log()
            val held = subject.clears
            subject.clear()

            subject.recordUnlessCleared(link(at = 1), held)
            subject.recordUnlessCleared(link(at = 2), subject.clears)

            assertEquals(listOf(2L), subject.snapshot().map { it.atMillis })
        }

    @Test
    fun recordingSurvivesTheClockSteppingBackAfterAClear() =
        runTest {
            var now = 1_000L
            val subject = log(clock = { now })
            subject.clear()
            now = 500L

            subject.record(link(at = now))

            assertEquals(listOf(500L), subject.snapshot().map { it.atMillis })
        }

    @Test
    fun aClearWhoseCallerIsCancelledMidwayStillWipesFileAndMemory() =
        runTest {
            val parked = java.util.concurrent.CopyOnWriteArrayList<Runnable>()
            val parking =
                object : CoroutineDispatcher() {
                    override fun dispatch(
                        context: CoroutineContext,
                        block: Runnable,
                    ) {
                        parked += block
                    }
                }
            val subject =
                FileDiagnosticsLog(
                    file = file(),
                    prefs = FakePreferenceBackend(),
                    scope = this,
                    clock = { currentTime },
                    ioDispatcher = parking,
                )
            subject.record(link(at = 1))
            subject.flush()
            assertTrue(file().exists())

            val caller = launch { subject.clear() }
            runCurrent()
            assertEquals("the file work is parked on the IO dispatcher", 1, parked.size)
            caller.cancel()
            runCurrent()
            parked.forEach { Dispatchers.IO.dispatch(coroutineContext, it) }
            caller.join()

            assertFalse("the file must go", file().exists())
            assertTrue("memory must go with it", subject.snapshot().isEmpty())
            assertEquals(1L, subject.clears)
        }

    @Test
    fun clearCountGoesUpWithEveryClear() =
        runTest {
            val subject = log()
            assertEquals(0L, subject.clears)
            subject.clear()
            subject.clear()
            assertEquals(2L, subject.clears)
        }

    @Test
    fun aFailureStreakInProgressNeverComesBackAfterAClearEvenIfTheClockStepsBack() =
        runTest {
            // The collapser's clock reads later than the log's: the wall clock stepped back, so no
            // timestamp comparison could tell the old streak from a new one. Only discarding it can.
            val subject = log(clock = { 1_000L })
            val collapser = LinkEventCollapser(subject, LinkPlane.CONTROL, clock = { 5_000L })
            collapser.failure(LinkFailure.TIMEOUT)
            collapser.failure(LinkFailure.TIMEOUT)

            subject.clear()
            collapser.failure(LinkFailure.NOT_PAIRED)
            LinkEventCollapser.flushAll()

            val failures = subject.snapshot().filterIsInstance<LinkEvent>().map { it.failure }
            assertEquals(listOf(LinkFailure.NOT_PAIRED), failures)
        }

    @Test
    fun aSuccessAfterAClearIsNotRateLimitedByOneBeforeIt() =
        runTest {
            val subject = log(clock = { 1_000L })
            val collapser =
                LinkEventCollapser(subject, LinkPlane.DATA, clock = { 5_000L }, okMinIntervalMillis = 60_000L)
            collapser.ok()

            subject.clear()
            collapser.ok()

            assertEquals(1, subject.snapshot().filterIsInstance<LinkEvent>().size)
        }

    @Test
    fun retainsAtMost5000Events() =
        runTest {
            val subject = log()
            repeat(5_001) { subject.record(link(at = it.toLong())) }

            val events = subject.snapshot()

            assertEquals(5_000, events.size)
            assertEquals(1L, events.first().atMillis)
            assertEquals(5_000L, events.last().atMillis)
        }

    @Test
    fun dropsEventsOlderThan7Days() =
        runTest {
            var now = 0L
            val subject = log(clock = { now })
            subject.record(link(at = 0L))
            now = 8 * day
            subject.record(link(at = now))

            assertEquals(listOf(8 * day), subject.snapshot().map { it.atMillis })
        }

    @Test
    fun survivesARestart() =
        runTest {
            val first = log()
            first.record(link(at = 1L, repeats = 3))
            first.record(
                wake(2L),
            )
            first.flush()

            val second = log()

            assertEquals(first.snapshot(), second.snapshot())
            assertEquals(2, second.snapshot().size)
        }

    @Test
    fun skipsACorruptLine() =
        runTest {
            val first = log()
            first.record(link(at = 1L))
            first.flush()
            file().appendText("{\"type\":\"link\",\"atMill\n")
            file().appendText("not json at all\n")
            first.record(link(at = 2L))
            first.flush()

            val second = log()

            assertEquals(listOf(1L, 2L), second.snapshot().map { it.atMillis })
        }

    @Test
    fun recordWhileDisabledStoresNothing() =
        runTest {
            val subject = log()
            subject.setEnabled(false)
            subject.record(link(at = 1L))
            subject.flush()

            assertFalse(subject.enabled.value)
            assertTrue(subject.snapshot().isEmpty())
            assertFalse(file().exists())
        }

    @Test
    fun theEnabledFlagSurvivesARestartAndDefaultsOn() =
        runTest {
            val prefs = FakePreferenceBackend()
            assertTrue(log(prefs).enabled.value)

            log(prefs).setEnabled(false)

            assertFalse(log(prefs).enabled.value)
        }

    @Test
    fun clearEmptiesMemoryAndFileAndALateFlushDoesNotRecreateIt() =
        runTest {
            val subject = log()
            subject.record(link(at = 1L))
            subject.flush()
            subject.record(link(at = 2L))

            subject.clear()
            advanceTimeBy(60_000)
            advanceUntilIdle()

            assertTrue(subject.snapshot().isEmpty())
            assertFalse(file().exists())
        }

    @Test
    fun aFlushScheduledBeforeClearCannotWriteAfterIt() =
        runTest {
            val subject = log()
            repeat(10) { subject.record(link(at = it.toLong())) }
            // The 5 s timer is armed; clear runs before it fires.
            subject.clear()
            advanceUntilIdle()

            assertFalse(file().exists())
            assertTrue(subject.snapshot().isEmpty())
        }

    @Test
    fun recordsKeepFlowingAfterAClear() =
        runTest {
            val subject = log()
            subject.record(link(at = 1L))
            subject.clear()
            subject.record(link(at = 2L))
            subject.flush()

            assertEquals(listOf(2L), log().snapshot().map { it.atMillis })
        }

    @Test
    fun theFileIsWrittenInBatchesNotOnEveryRecord() =
        runTest {
            val subject = log()
            subject.record(link(at = 1L))
            advanceTimeBy(1_000)
            assertFalse(file().exists())

            advanceTimeBy(5_000)
            advanceUntilIdle()

            assertEquals(1, file().readLines().size)
        }

    @Test
    fun fiftyEventsFlushWithoutWaitingForTheTimer() =
        runTest {
            val subject = log()
            repeat(50) { subject.record(link(at = it.toLong())) }
            runCurrent()

            assertEquals(0L, currentTime)
            assertEquals(50, file().readLines().size)
        }

    @Test
    fun aPruneRewritesTheFileToTheRetainedEvents() =
        runTest {
            val subject = log(maxEvents = 3)
            repeat(5) { subject.record(link(at = it.toLong())) }
            subject.flush()

            val lines = file().readLines()

            assertEquals(3, lines.size)
            assertEquals(listOf(2L, 3L, 4L), log(maxEvents = 3).snapshot().map { it.atMillis })
        }

    @Test
    fun exportTextHasOneLinePerEventAndNoFreeText() =
        runTest {
            val subject = log()
            subject.record(link(at = 1_000L, repeats = 3))
            subject.record(
                WakeEvent(
                    2_000L,
                    WakeKind.VOICE_MATCH_REJECTED,
                    peakScore = 0.31f,
                    threshold = 0.3f,
                    matchScore = 0.4f,
                ),
            )
            subject.record(
                TurnEvent(
                    atMillis = 3_000L,
                    mode = TurnMode.VOICE_OVERLAY,
                    servedBy = ServedBy.MAC,
                    ok = true,
                    failure = null,
                    wakeToMicOpenMillis = 100L,
                    speechEndToTranscriptMillis = 200L,
                    transcriptToFirstByteMillis = 300L,
                    firstByteToFirstAudioMillis = 400L,
                ),
            )

            val lines = subject.exportText().trimEnd().lines()

            assertEquals(3, lines.size)
            assertTrue(lines[0].startsWith("1970-01-01T00:00:01Z link "))
            assertTrue(lines[0].contains("plane=DATA"))
            assertTrue(lines[0].contains("failure=TIMEOUT"))
            assertTrue(lines[0].contains("repeats=3"))
            assertTrue(lines[1].contains("kind=VOICE_MATCH_REJECTED"))
            assertTrue(lines[2].contains("firstByteToFirstAudio=400"))
        }

    @Test
    fun sweepsALeftoverTempFileOnLoad() =
        runTest {
            val temp = File(tmp.root, "diagnostics-123.tmp").apply { writeText("{}") }

            log().snapshot()

            assertFalse(temp.exists())
        }

    @Test
    fun sweepsALeftoverTempFileOnClear() =
        runTest {
            val subject = log()
            subject.snapshot()
            val temp = File(tmp.root, "diagnostics-456.tmp").apply { writeText("{}") }

            subject.clear()

            assertFalse(temp.exists())
        }

    @Test
    fun expiredEventsLeaveTheDiskWhenOnlySnapshotNoticedThem() =
        runTest {
            var now = 0L
            val subject = log(clock = { now })
            subject.record(link(at = 0L))
            subject.flush()
            now = 8 * day

            subject.snapshot()
            subject.flush()

            assertTrue(file().readLines().isEmpty())
        }

    @Test
    fun expiredEventsLeaveTheDiskWhenOnlyFlushNoticedThem() =
        runTest {
            var now = 0L
            val subject = log(clock = { now })
            subject.record(link(at = 0L))
            subject.flush()
            now = 8 * day

            subject.flush()

            assertTrue(file().readLines().isEmpty())
        }

    @Test
    fun aBackwardClockJumpDoesNotKeepAnExpiredEventBehindANewerOne() =
        runTest {
            var now = 20 * day
            val subject = log(clock = { now })
            subject.snapshot() // let the loader finish, so the records below are not re-sorted by it
            subject.record(link(at = now))
            now = 10 * day
            subject.record(link(at = now))
            now = 19 * day

            assertEquals(listOf(20 * day), subject.snapshot().map { it.atMillis })
        }

    @Test
    fun aFailedRewriteIsRetriedOnTheNextFlush() =
        runTest {
            // A directory in the file's place makes the atomic rename fail.
            File(file(), "block").apply { parentFile?.mkdirs() }.writeText("x")
            val subject = log(maxEvents = 2)
            repeat(4) { subject.record(link(at = it.toLong())) }
            subject.flush()
            file().deleteRecursively()

            subject.flush()

            assertEquals(2, file().readLines().size)
            assertEquals(listOf(2L, 3L), log(maxEvents = 2).snapshot().map { it.atMillis })
        }
}
