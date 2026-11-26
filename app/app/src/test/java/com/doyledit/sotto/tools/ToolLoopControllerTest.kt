// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.diagnostics.FakeDeviceContext
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import com.doyledit.sotto.tools.control.ControlMessage
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.ControlStreamException
import com.doyledit.sotto.tools.control.ControlStreamOpener
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.ResultStatus
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * Unit tests for [ToolLoopController], the phone-side control-stream driver (docs/specs/
 * tools.md sections 3 and 4.3). They drive the controller against the same in-memory
 * control-stream double [ToolInvocationHandlerTest] uses, asserting: an inbound `tool.invoke`
 * is pumped through the handler and its `tool.result` written back, an unregistered tool
 * resolves to `unavailable`, cancelling the loop closes the current stream (teardown), and the
 * loop reconnects after the stream drops.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ToolLoopControllerTest {
    private class FakeControlStream(
        private val throwOnClose: Boolean = false,
    ) : ControlStream {
        private val inbound = Channel<ControlMessage>(Channel.UNLIMITED)
        private val lock = Mutex()
        private val frames = mutableListOf<ControlMessage>()

        @Volatile
        var closed: Boolean = false
            private set

        override suspend fun send(message: ControlMessage) {
            lock.withLock { frames.add(message) }
        }

        override suspend fun receive(): ControlMessage? = inbound.receiveCatching().getOrNull()

        override fun close() {
            closed = true
            inbound.close()
            // A real socket close (LocalSocket) can throw IOException, most likely right after a
            // transport fault. The controller must survive it and keep reconnecting.
            if (throwOnClose) throw IOException("close failed")
        }

        suspend fun deliver(message: ControlMessage) = inbound.send(message)

        fun endInbound() = inbound.close()

        suspend fun sent(): List<ControlMessage> = lock.withLock { frames.toList() }
    }

    private val grantedAll = CapabilitySnapshot(setOf(Capability.ALARMS), shizuku = true)
    private val okExecutor = DeviceToolExecutor { _, _ -> ToolOutcome.Ok(buildJsonObject { put("ran", true) }) }

    private fun handlerFactory(executor: DeviceToolExecutor): (ControlStream) -> ToolInvocationHandler =
        { stream ->
            ToolInvocationHandler(
                stream = stream,
                availability = ToolAvailability.of({ true }, { grantedAll }),
                executor = executor,
                prompter = { Decision.APPROVED },
                elevated = { _, _ -> ElevatedActionDecision.Allow },
                config = HandlerConfig(ids = { "id" }, now = { 0.0 }),
            )
        }

    private fun invoke(tool: String): ControlMessage.ToolInvoke =
        ControlMessage.ToolInvoke(
            id = "in",
            turnId = "turn_1",
            ts = 0.0,
            invocationId = "call_1",
            tool = tool,
            arguments = buildJsonObject { put("k", "v") },
            risk = Risk.LOW,
            requiresConfirmation = false,
            summary = "Do $tool?",
        )

    private fun List<ControlMessage>.results() = filterIsInstance<ControlMessage.ToolResult>()

    @Test
    fun pumpsAToolInvokeThroughTheHandlerAndWritesTheResultBack() =
        runTest {
            val stream = FakeControlStream()
            val controller = ToolLoopController(ControlStreamOpener { stream }, handlerFactory(okExecutor), 10)
            val job = launch { controller.run() }

            stream.deliver(invoke("set_timer"))
            runCurrent()

            val sent = stream.sent()
            assertTrue("caps.report opens the stream", sent.first() is ControlMessage.CapsReport)
            val result = sent.results().single()
            assertEquals(ResultStatus.OK, result.status)
            assertEquals("call_1", result.invocationId)
            job.cancelAndJoin()
        }

    @Test
    fun anUnregisteredToolResolvesToUnavailable() =
        runTest {
            val stream = FakeControlStream()
            val factory = handlerFactory(DeviceToolExecutorRegistry())
            val controller = ToolLoopController(ControlStreamOpener { stream }, factory, 10)
            val job = launch { controller.run() }

            stream.deliver(invoke("set_timer"))
            runCurrent()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.UNAVAILABLE, result.status)
            assertEquals(DeviceToolExecutorRegistry.NO_EXECUTOR, result.error?.code)
            job.cancelAndJoin()
        }

    @Test
    fun cancellingTheLoopClosesTheStream() =
        runTest {
            val stream = FakeControlStream()
            val controller = ToolLoopController(ControlStreamOpener { stream }, handlerFactory(okExecutor), 10)
            val job = launch { controller.run() }
            runCurrent() // open the stream and start the handler (caps.report sent)

            assertTrue(stream.sent().any { it is ControlMessage.CapsReport })
            assertFalse("still attached before teardown", stream.closed)

            job.cancelAndJoin()

            assertTrue("teardown closes the stream", stream.closed)
        }

    @Test
    fun reconnectsAfterTheStreamDrops() =
        runTest {
            val streams = mutableListOf<FakeControlStream>()
            val opener = ControlStreamOpener { FakeControlStream().also { streams.add(it) } }
            val controller = ToolLoopController(opener, handlerFactory(okExecutor), 1_000)
            val job = launch { controller.run() }
            runCurrent() // first connect

            assertEquals(1, streams.size)
            streams[0].endInbound() // the stream drops
            advanceUntilIdle() // wait past the reconnect delay and re-dial

            assertEquals("a second stream was opened after the drop", 2, streams.size)
            assertTrue(streams[1].sent().any { it is ControlMessage.CapsReport })
            job.cancelAndJoin()
        }

    @Test
    fun aStreamCloseThatThrowsDoesNotKillTheReconnectLoop() =
        runTest {
            val streams = mutableListOf<FakeControlStream>()
            val opener = ControlStreamOpener { FakeControlStream(throwOnClose = true).also { streams.add(it) } }
            val controller = ToolLoopController(opener, handlerFactory(okExecutor), 1_000)
            val job = launch { controller.run() }
            runCurrent() // first connect

            assertEquals(1, streams.size)
            streams[0].endInbound() // the stream drops; the ensuing close() throws
            advanceUntilIdle() // the thrown close must not stop the loop

            assertEquals("a close() that throws must not stop the reconnect loop", 2, streams.size)
            job.cancelAndJoin()
        }

    @Test
    fun reportsAnOpenedStreamToTheDialListener() =
        runTest {
            val results = mutableListOf<Boolean>()
            val controller =
                ToolLoopController(
                    ControlStreamOpener { FakeControlStream() },
                    handlerFactory(okExecutor),
                    1_000,
                    onDialResult = { results.add(it) },
                )
            val job = launch { controller.run() }
            runCurrent()

            assertEquals(listOf(true), results)
            job.cancelAndJoin()
        }

    @Test
    fun reportsEachFailedDialToTheDialListener() =
        runTest {
            // The link-loss alert rides this: a run of failures is what it waits for (#301).
            val results = mutableListOf<Boolean>()
            val opener = ControlStreamOpener { throw ControlStreamException("no reachable Mac") }
            val controller =
                ToolLoopController(opener, handlerFactory(okExecutor), 100, 10_000, onDialResult = { results.add(it) })
            val job = launch { controller.run() }

            advanceTimeBy(1_000)
            runCurrent()
            job.cancelAndJoin()

            assertTrue("several failed dials were reported", results.size >= 4)
            assertTrue("all of them failed", results.none { it })
        }

    @Test
    fun backsOffOnConsecutiveOpenFailures() =
        runTest {
            val scheduler = testScheduler
            val attemptTimes = mutableListOf<Long>()
            val opener =
                ControlStreamOpener {
                    attemptTimes.add(scheduler.currentTime)
                    throw ControlStreamException("no reachable Mac")
                }
            val controller = ToolLoopController(opener, handlerFactory(okExecutor), 100, 10_000)
            val job = launch { controller.run() }

            advanceTimeBy(1_000) // let several failed dials back off
            runCurrent()
            job.cancelAndJoin()

            // Dials at t = 0, 100, 300, 700: the wait doubles (100, 200, 400) after each failure.
            assertTrue("several retries happened", attemptTimes.size >= 4)
            val gaps = attemptTimes.zipWithNext { a, b -> b - a }
            assertEquals(100L, gaps[0])
            assertEquals(200L, gaps[1])
            assertEquals(400L, gaps[2])
        }

    @Test
    fun aFailedDialRecordsAControlFailureAndAnOpenedStreamRecordsOk() =
        runTest {
            val log = RecordingDiagnosticsLog()
            var calls = 0
            val opener =
                ControlStreamOpener {
                    if (calls++ == 0) throw ControlStreamException("secret detail") else FakeControlStream()
                }
            val controller =
                ToolLoopController(
                    opener,
                    handlerFactory(okExecutor),
                    100,
                    10_000,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            val job = launch { controller.run() }
            advanceTimeBy(500)
            runCurrent()
            job.cancelAndJoin()

            assertTrue(log.links.all { it.plane == LinkPlane.CONTROL })
            assertEquals(listOf(false, true), log.links.map { it.ok })
            assertEquals(LinkFailure.SIDECAR_DOWN, log.links[0].failure)
            assertTrue(log.events.none { it.toString().contains("secret detail") })
        }

    @Test
    fun aStreamThatOpenedThenEndedRecordsDroppedWithItsLifetime() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val stream = FakeControlStream()
            var opened = false
            val controller =
                ToolLoopController(
                    ControlStreamOpener {
                        if (opened) throw ControlStreamException("down") else stream.also { opened = true }
                    },
                    handlerFactory(okExecutor),
                    100,
                    10_000,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            val job = launch { controller.run() }
            runCurrent()
            advanceTimeBy(5_000)
            stream.endInbound()
            runCurrent()
            advanceTimeBy(1_000)
            runCurrent()
            job.cancelAndJoin()

            val dropped = log.links.first { it.failure == LinkFailure.DROPPED }
            assertEquals(5_000L, dropped.durationMillis)
        }

    @Test
    fun cancellingTheLoopRecordsNoDrop() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val controller =
                ToolLoopController(
                    ControlStreamOpener { FakeControlStream() },
                    handlerFactory(okExecutor),
                    100,
                    10_000,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            val job = launch { controller.run() }
            runCurrent()
            job.cancelAndJoin()
            assertTrue(log.links.none { it.failure == LinkFailure.DROPPED })
        }

    @Test
    fun anUnpairedDialRecordsNotPairedNotSidecarDown() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val opener = ControlStreamOpener { throw ControlStreamException("no paired Mac to dial", "not_paired") }
            val controller =
                ToolLoopController(
                    opener,
                    handlerFactory(okExecutor),
                    100,
                    10_000,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            val job = launch { controller.run() }
            advanceTimeBy(500)
            runCurrent()
            job.cancelAndJoin()
            LinkEventCollapser.flushAll()

            assertEquals(LinkFailure.NOT_PAIRED, log.links.first().failure)
        }

    @Test
    fun aClockThatJumpsBackNeverWritesANegativeDuration() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val stream = FakeControlStream()
            var opened = false
            var wall = 10_000_000L
            val controller =
                ToolLoopController(
                    ControlStreamOpener {
                        if (opened) throw ControlStreamException("down") else stream.also { opened = true }
                    },
                    handlerFactory(okExecutor),
                    100,
                    10_000,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { wall },
                )
            val job = launch { controller.run() }
            runCurrent()
            wall -= 3_600_000
            stream.endInbound()
            runCurrent()
            advanceTimeBy(500)
            runCurrent()
            job.cancelAndJoin()
            LinkEventCollapser.flushAll()

            assertTrue(log.links.all { (it.durationMillis ?: 0L) >= 0L })
        }

    @Test
    fun anOpenThenDropLoopFoldsIntoFewLinesBecauseTheOkRateLimitIsWired() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val controller =
                ToolLoopController(
                    ControlStreamOpener { FakeControlStream().also { it.endInbound() } },
                    handlerFactory(okExecutor),
                    100,
                    10_000,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            val job = launch { controller.run() }
            advanceTimeBy(1_500)
            runCurrent()
            job.cancelAndJoin()
            LinkEventCollapser.flushAll()

            assertTrue("lines: ${log.links.size}", log.links.size <= 4)
            assertTrue(log.links.sumOf { it.repeats } >= 10)
        }
}
