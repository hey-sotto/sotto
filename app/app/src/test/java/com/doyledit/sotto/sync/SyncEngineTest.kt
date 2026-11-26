// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.diagnostics.FakeDeviceContext
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The reconnect loop (docs/specs/sync.md section 10 step 7): a session that ends is retried
 * after the base delay, a dial that fails backs off exponentially, and the stream is always
 * closed. `test:ci`: the opener and session are doubles, so no sidecar is involved.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SyncEngineTest {
    @Test
    fun `a session that ends cleanly reconnects after the base delay`() =
        runTest {
            val streams = mutableListOf<FakeSyncStream>()
            val engine =
                SyncEngine(
                    opener = {
                        FakeSyncStream().also {
                            streams += it
                            it.endOfStream()
                        }
                    },
                    sessionFactory = { stream -> session(stream) },
                    baseReconnectDelayMillis = 2_000,
                )
            backgroundScope.launch { engine.run() }

            runCurrent()
            assertEquals(1, streams.size)
            assertTrue("the stream must be closed before re-dialing", streams.single().closed)

            advanceTimeBy(2_001)
            runCurrent()

            assertEquals(2, streams.size)
        }

    @Test
    fun `a failed dial backs off exponentially up to the ceiling`() =
        runTest {
            var dials = 0
            val engine =
                SyncEngine(
                    opener = {
                        dials += 1
                        throw SyncStreamException("no Mac is paired")
                    },
                    sessionFactory = { stream -> session(stream) },
                    baseReconnectDelayMillis = 1_000,
                    maxReconnectDelayMillis = 4_000,
                )
            backgroundScope.launch { engine.run() }
            runCurrent()

            assertEquals(1, dials)

            advanceTimeBy(1_001)
            runCurrent()
            assertEquals(2, dials)

            // The second wait is doubled, so the same 1 s does not buy another dial.
            advanceTimeBy(1_001)
            runCurrent()
            assertEquals(2, dials)

            advanceTimeBy(1_000)
            runCurrent()
            assertEquals(3, dials)
        }

    @Test
    fun `a session that throws is retried rather than ending the loop`() =
        runTest {
            var opens = 0
            val engine =
                SyncEngine(
                    opener = {
                        opens += 1
                        FakeSyncStream()
                    },
                    sessionFactory = { throw SyncProtocolException("the Mac sent garbage") },
                    baseReconnectDelayMillis = 2_000,
                )
            backgroundScope.launch { engine.run() }
            runCurrent()
            advanceTimeBy(2_001)
            runCurrent()

            assertEquals(2, opens)
        }

    @Test
    fun `a Mac that admits the stream but never answers hello is redialed after the bound`() =
        runTest {
            // A sidecar newer than the orchestrator, an acceptor paused by a panic lock, or a
            // half-open link: the stream opens and nothing ever answers. The session must give
            // up so the loop redials, rather than parking on the stream forever.
            val streams = mutableListOf<FakeSyncStream>()
            val engine =
                SyncEngine(
                    opener = { FakeSyncStream().also { streams += it } },
                    sessionFactory = { stream ->
                        val mirror = InMemorySyncMirror()
                        SyncSession(stream, mirror, SyncOutbox(mirror), helloAckTimeoutMillis = 10_000)
                    },
                    baseReconnectDelayMillis = 2_000,
                )
            backgroundScope.launch { engine.run() }
            runCurrent()
            assertEquals(1, streams.size)

            advanceTimeBy(10_001)
            runCurrent()
            assertTrue("the unanswered stream must be closed", streams.single().closed)

            advanceTimeBy(2_000)
            runCurrent()
            assertEquals(2, streams.size)
        }

    @Test
    fun `pausing for an erase ends the live session so a late ack cannot write into the erased mirror`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            val heard = mutableListOf<SyncChange>()
            val listener =
                object : SyncSessionListener {
                    override suspend fun onRemote(change: SyncChange) {
                        heard += change
                    }
                }
            val stream = FakeSyncStream()
            var opens = 0
            val engine =
                SyncEngine(
                    opener = {
                        opens += 1
                        if (opens == 1) stream else throw SyncStreamException("unpaired")
                    },
                    sessionFactory = {
                        SyncSession(it, mirror, outbox, pingIntervalMillis = 1_000_000_000L, listener = listener)
                    },
                )
            backgroundScope.launch { engine.run() }
            runCurrent()
            stream.reply(message("hello_ack") { put("epoch", "e1") })
            stream.reply(
                message("batch") {
                    putJsonArray("changes") {}
                    put("next_cursor", 0)
                    put("has_more", false)
                },
            )
            runCurrent()
            outbox.write(SyncChange(SyncEntity.Chat, "c1", SyncOp.Upsert, 9L, "", fields = JsonObject(emptyMap())))
            runCurrent()
            assertEquals(1, stream.sentOfType("push").size)

            engine.withSessionsPaused { mirror.reset(keepDirty = emptySet()) }
            // The Mac's answer to the pre-erase push arrives late.
            stream.reply(staleAck("c1"))
            runCurrent()

            assertTrue(stream.closed)
            assertTrue(mirror.snapshot.value.records.isEmpty())
            assertEquals(0L, mirror.cursor())
            assertTrue(heard.isEmpty())
        }

    /** A `push_ack` saying [id] lost to a newer Mac record, which it carries. */
    @Test
    fun `a failed dial records a SYNC failure and an opened stream records ok`() =
        runTest {
            val log = RecordingDiagnosticsLog()
            var dials = 0
            val engine =
                SyncEngine(
                    opener = {
                        if (dials++ == 0) throw SyncStreamException("secret detail")
                        FakeSyncStream().also { it.endOfStream() }
                    },
                    sessionFactory = { stream -> session(stream) },
                    baseReconnectDelayMillis = 100,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            backgroundScope.launch { engine.run() }
            advanceTimeBy(150)
            runCurrent()

            assertTrue(log.links.all { it.plane == LinkPlane.SYNC })
            assertEquals(LinkFailure.SIDECAR_DOWN, log.links.first { !it.ok }.failure)
            assertTrue(log.links.any { it.ok })
            assertTrue(log.events.none { it.toString().contains("secret detail") })
        }

    @Test
    fun `a stream that opened then ended records DROPPED with its lifetime`() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val stream = FakeSyncStream()
            var dials = 0
            val engine =
                SyncEngine(
                    opener = {
                        if (dials++ == 0) stream else throw SyncStreamException("down")
                    },
                    sessionFactory = { s -> session(s) },
                    baseReconnectDelayMillis = 100,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            backgroundScope.launch { engine.run() }
            runCurrent()
            advanceTimeBy(3_000)
            stream.endOfStream()
            runCurrent()
            advanceTimeBy(500)
            runCurrent()

            val dropped = log.links.first { it.failure == LinkFailure.DROPPED }
            assertEquals(3_000L, dropped.durationMillis)
        }

    @Test
    fun `an open then drop loop folds into few lines because the ok rate limit is wired`() =
        runTest {
            val log = RecordingDiagnosticsLog()
            val engine =
                SyncEngine(
                    opener = { FakeSyncStream().also { it.endOfStream() } },
                    sessionFactory = { s -> session(s) },
                    baseReconnectDelayMillis = 100,
                    diagnostics = log,
                    deviceContext = FakeDeviceContext,
                    clock = { currentTime },
                )
            val job = launch { engine.run() }
            advanceTimeBy(1_500)
            runCurrent()
            job.cancelAndJoin()
            LinkEventCollapser.flushAll()

            assertTrue("lines: ${log.links.size}", log.links.size <= 4)
            assertTrue(log.links.sumOf { it.repeats } >= 10)
        }

    private fun staleAck(id: String): JsonObject {
        val fields = JsonObject(emptyMap())
        val winner = SyncChange(SyncEntity.Chat, id, SyncOp.Upsert, 20L, "mac", seq = 5, fields = fields)
        return message("push_ack") {
            putJsonArray("results") {
                add(
                    buildJsonObject {
                        put("id", id)
                        put("status", "stale")
                        put("winner", winner.toWire())
                    },
                )
            }
        }
    }

    private fun message(
        type: String,
        body: kotlinx.serialization.json.JsonObjectBuilder.() -> Unit,
    ): JsonObject =
        buildJsonObject {
            put("type", type)
            body()
        }

    private fun session(stream: SyncStream): SyncSession {
        val mirror = InMemorySyncMirror()
        return SyncSession(stream, mirror, SyncOutbox(mirror))
    }
}
