// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * The bounded wait for `hello_ack` (docs/specs/sync.md section 5.2). The keepalive only starts
 * after the handshake, so a Mac that admits the stream and never answers must still end the
 * session, closing the stream so a blocking read unwinds and the engine redials. `test:ci`: the
 * Mac is a [FakeSyncStream] (or a stream whose read ignores cancellation) on virtual time.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SyncSessionHelloAckTest {
    @Test
    fun `a Mac that never answers hello is given up on within the hello_ack bound and the stream is closed`() =
        runTest {
            val stream = FakeSyncStream()
            val failure = runSession(stream, helloAckTimeout = 10_000)
            runCurrent()
            assertEquals(1, stream.sentOfType("hello").size)

            advanceTimeBy(9_999)
            runCurrent()
            assertFalse("the bound has not passed yet", failure.isCompleted)

            advanceTimeBy(2)
            runCurrent()

            assertTrue(failure.isCompleted)
            assertTrue(failure.getCompleted() is SyncProtocolException)
            assertTrue("the unanswered stream must be closed", stream.closed)
            assertTrue(stream.sentOfType("pull").isEmpty())
        }

    @Test
    fun `a hello_ack wait parked in a read only closing ends is still bounded`() =
        runTest {
            // The production read is a blocking socket read that cancellation cannot interrupt;
            // only closing the stream makes it fail. The bound has to close it, not just cancel.
            val stream = ReadEndsOnlyOnClose()
            val failure = runSession(stream, helloAckTimeout = 5_000)
            runCurrent()

            advanceTimeBy(5_001)
            runCurrent()

            assertTrue(failure.isCompleted)
            assertTrue(failure.getCompleted() is SyncProtocolException)
            assertTrue(stream.closed.isCompleted)
        }

    @Test
    fun `a hello_ack inside the bound keeps the session attached past it`() =
        runTest {
            val stream = FakeSyncStream()
            val failure = runSession(stream, helloAckTimeout = 10_000)
            runCurrent()
            advanceTimeBy(9_000)
            stream.reply(
                buildJsonObject {
                    put("type", "hello_ack")
                    put("protocol_version", SYNC_PROTOCOL_VERSION)
                    put("epoch", "0190c0")
                    put("full_resync", false)
                    put("head", 0)
                },
            )
            runCurrent()

            advanceTimeBy(60_000)
            runCurrent()

            assertFalse(failure.isCompleted)
            assertFalse(stream.closed)
            assertEquals(1, stream.sentOfType("pull").size)
        }

    @Test
    fun `the default hello_ack bound is 10 s`() {
        assertEquals(10_000L, SyncSession.DEFAULT_HELLO_ACK_TIMEOUT_MILLIS)
    }

    /** Run a session in the background; the deferred completes with whatever ended it. */
    private fun TestScope.runSession(
        stream: SyncStream,
        helloAckTimeout: Long,
    ): CompletableDeferred<Throwable> {
        val failure = CompletableDeferred<Throwable>()
        val mirror = InMemorySyncMirror()
        backgroundScope.launch {
            runCatching {
                SyncSession(
                    stream,
                    mirror,
                    SyncOutbox(mirror),
                    pingIntervalMillis = FOREVER,
                    helloAckTimeoutMillis = helloAckTimeout,
                ).run()
            }.exceptionOrNull()?.let(failure::complete)
        }
        return failure
    }

    /** A stream whose read ignores cancellation and fails only once the stream is closed. */
    private class ReadEndsOnlyOnClose : SyncStream {
        val closed = CompletableDeferred<Unit>()
        override val deviceId: String = "phone-endpoint"

        override suspend fun send(message: JsonObject) = Unit

        override suspend fun receive(): JsonObject? =
            withContext(NonCancellable) {
                closed.await()
                throw IOException("socket closed")
            }

        override fun close() {
            closed.complete(Unit)
        }
    }

    private companion object {
        /** A keepalive interval no test advances to. */
        const val FOREVER = 1_000_000_000L
    }
}
