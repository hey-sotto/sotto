// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The `sotto/sync/1` session: handshake, drain, push and ack, live batches, full resync,
 * and the keepalive (docs/specs/sync.md sections 5 and 10). These are `test:ci` checks: the
 * whole protocol runs against [FakeSyncStream] with no sidecar and no Mac.
 *
 * The tests drive virtual time with `runCurrent()` rather than `advanceUntilIdle()` so the
 * keepalive timer only fires in the test that is actually about the keepalive.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SyncSessionTest {
    @Test
    fun `hello carries the durable cursor and epoch, and the drain pulls from it`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(emptyList(), nextCursor = 44_119)
            mirror.rememberEpoch("0190c0")
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror).run() }
            runCurrent()

            val hello = stream.onlySentOfType("hello")
            assertEquals(SYNC_PROTOCOL_VERSION, hello["protocol_version"]?.jsonPrimitive?.content?.toInt())
            assertEquals("phone-endpoint", hello["device_id"]?.jsonPrimitive?.content)
            assertEquals(44_119L, hello["cursor"]?.jsonPrimitive?.longOrNull)
            assertEquals("0190c0", hello["epoch"]?.jsonPrimitive?.content)

            stream.reply(helloAck(head = 44_120))
            runCurrent()

            assertEquals(44_119L, stream.onlySentOfType("pull")["since"]?.jsonPrimitive?.longOrNull)
        }

    @Test
    fun `a paged drain pulls again until has_more is false, then pushes`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            outbox.write(localChat("local-1", updatedAt = 9))
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            runCurrent()
            stream.reply(helloAck(head = 2))
            runCurrent()

            stream.reply(batch(listOf(macChat("c1", seq = 1)), nextCursor = 1, hasMore = true))
            runCurrent()

            assertEquals(listOf(0L, 1L), stream.sentOfType("pull").map { it["since"]?.jsonPrimitive?.longOrNull })
            assertTrue("a push must wait for the drain", stream.sentOfType("push").isEmpty())

            stream.reply(batch(listOf(macChat("c2", seq = 2)), nextCursor = 2, hasMore = false))
            runCurrent()

            assertEquals(2L, mirror.cursor())
            assertEquals(
                listOf("c1", "c2"),
                mirror.snapshot.value
                    .live(SyncEntity.Chat)
                    .map { it.id }
                    .filter { it != "local-1" }
                    .sorted(),
            )
            val pushed = stream.onlySentOfType("push")["changes"]?.jsonArray?.single()?.jsonObject
            assertEquals("local-1", pushed?.get("id")?.jsonPrimitive?.content)
            // The local write was authored before the endpoint id was known; the session stamps it.
            assertEquals("phone-endpoint", pushed?.get("updated_by")?.jsonPrimitive?.content)
        }

    @Test
    fun `an applied ack clears the dirty flag and records the assigned seq`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            outbox.write(localChat("local-1", updatedAt = 9))
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            drain(stream)

            stream.reply(
                buildJsonObject {
                    put("type", "push_ack")
                    putJsonArray("results") {
                        add(
                            buildJsonObject {
                                put("id", "local-1")
                                put("status", "applied")
                                put("seq", 44_231)
                            },
                        )
                    }
                },
            )
            runCurrent()

            assertTrue(mirror.pending().isEmpty())
            assertEquals(44_231L, mirror.snapshot.value.records.getValue("local-1").change.seq)
        }

    @Test
    fun `a stale ack adopts the winner the Mac returned and does not resend`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            outbox.write(localChat("c1", updatedAt = 9))
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            drain(stream)

            stream.reply(
                buildJsonObject {
                    put("type", "push_ack")
                    putJsonArray("results") {
                        add(
                            buildJsonObject {
                                put("id", "c1")
                                put("status", "stale")
                                put("winner", macChat("c1", seq = 44_232, updatedAt = 50).toWire())
                            },
                        )
                    }
                },
            )
            runCurrent()

            assertTrue(mirror.pending().isEmpty())
            assertEquals(50L, mirror.snapshot.value.records.getValue("c1").change.updatedAt)
            // The winner sits far above the drained cursor, so the cursor waits for a batch.
            assertEquals(0L, mirror.cursor())
            assertEquals(1, stream.sentOfType("push").size)
        }

    @Test
    fun `a rejected ack dead-letters the change`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            outbox.write(localChat("c1", updatedAt = 9))
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            drain(stream)

            stream.reply(
                buildJsonObject {
                    put("type", "push_ack")
                    putJsonArray("results") {
                        add(
                            buildJsonObject {
                                put("id", "c1")
                                put("status", "rejected")
                                put("reason", "id encoding mismatch")
                            },
                        )
                    }
                },
            )
            runCurrent()

            assertTrue(mirror.pending().isEmpty())
            assertEquals("id encoding mismatch", mirror.snapshot.value.deadLetters.single().reason)
        }

    @Test
    fun `a full resync swaps the mirror only once the replacement pull has drained`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(listOf(macChat("stale", seq = 3)), nextCursor = 3)
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror).run() }
            runCurrent()
            stream.reply(helloAck(head = 2, fullResync = true, epoch = "new-epoch"))
            runCurrent()

            assertEquals(0L, stream.onlySentOfType("pull")["since"]?.jsonPrimitive?.longOrNull)

            stream.reply(batch(listOf(macChat("fresh-1", seq = 1)), nextCursor = 1, hasMore = true))
            runCurrent()

            assertTrue(
                "the old mirror stands until the resync drains",
                mirror.snapshot.value.records.containsKey("stale"),
            )

            stream.reply(batch(listOf(macChat("fresh-2", seq = 2)), nextCursor = 2, hasMore = false))
            runCurrent()

            assertNull(mirror.snapshot.value.records["stale"])
            assertEquals(2, mirror.snapshot.value.live(SyncEntity.Chat).size)
            assertEquals("new-epoch", mirror.epoch())
            assertEquals(2L, mirror.cursor())
        }

    @Test
    fun `a live batch after the drain is applied`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror).run() }
            drain(stream)

            stream.reply(batch(listOf(macChat("live", seq = 44_120)), nextCursor = 44_120, hasMore = false))
            runCurrent()

            assertEquals(44_120L, mirror.cursor())
            assertEquals(listOf("live"), mirror.snapshot.value.live(SyncEntity.Chat).map { it.id })
        }

    @Test
    fun `an inbound ping is answered with the same timestamp`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror).run() }
            drain(stream)

            stream.reply(
                buildJsonObject {
                    put("type", "ping")
                    put("t", 1_719_500_000_000)
                },
            )
            runCurrent()

            assertEquals(1_719_500_000_000L, stream.onlySentOfType("pong")["t"]?.jsonPrimitive?.longOrNull)
        }

    @Test
    fun `two unanswered pings tear the session down`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val stream = FakeSyncStream()
            val failure = kotlinx.coroutines.CompletableDeferred<Throwable>()
            backgroundScope.launch {
                runCatching { session(stream, mirror, pingInterval = 20_000).run() }
                    .exceptionOrNull()
                    ?.let(failure::complete)
            }
            drain(stream)

            advanceTimeBy(20_001)
            runCurrent()
            stream.reply(buildJsonObject { put("type", "pong") })
            runCurrent()
            advanceTimeBy(20_000)
            runCurrent()

            assertEquals(2, stream.sentOfType("ping").size)
            assertTrue("a pong resets the counter", !failure.isCompleted)

            advanceTimeBy(40_000)
            runCurrent()

            assertTrue(failure.isCompleted)
            assertTrue(failure.getCompleted() is SyncProtocolException)
            // The real reader parks in a blocking socket read that cancellation cannot
            // interrupt, so the keepalive has to close the stream itself or the session hangs
            // on a link that is already gone.
            assertTrue("the dead stream must be closed", stream.closed)
        }

    @Test
    fun `a Mac speaking a newer protocol version ends the session with an error frame`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val stream = FakeSyncStream()
            val failure = kotlinx.coroutines.CompletableDeferred<Throwable>()
            backgroundScope.launch {
                runCatching { session(stream, mirror).run() }.exceptionOrNull()?.let(failure::complete)
            }
            runCurrent()

            stream.reply(
                buildJsonObject {
                    put("type", "hello_ack")
                    put("protocol_version", SYNC_PROTOCOL_VERSION + 1)
                    put("epoch", "e1")
                    put("full_resync", false)
                    put("head", 0)
                },
            )
            runCurrent()

            assertEquals("protocol_version", stream.onlySentOfType("error")["code"]?.jsonPrimitive?.content)
            assertTrue(stream.sentOfType("pull").isEmpty())
            assertTrue(failure.isCompleted)
        }

    @Test
    fun `an unknown message type is ignored rather than fatal`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror).run() }
            drain(stream)

            stream.reply(buildJsonObject { put("type", "attachment_offer") })
            stream.reply(batch(listOf(macChat("after", seq = 9)), nextCursor = 9, hasMore = false))
            runCurrent()

            assertEquals(listOf("after"), mirror.snapshot.value.live(SyncEntity.Chat).map { it.id })
        }

    @Test
    fun `the listener hears each applied change and the end of the drain before the first push`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            val heard = mutableListOf<String>()
            val stream = FakeSyncStream()
            val listener =
                object : SyncSessionListener {
                    override suspend fun onRemote(change: SyncChange) {
                        heard += "remote:${change.id}"
                    }

                    override suspend fun afterDrain() {
                        heard += "drained:push=${stream.sentOfType("push").size}"
                        // A write the listener makes here must ride the session's first push.
                        outbox.write(localChat("seeded", updatedAt = 50))
                    }
                }
            backgroundScope.launch {
                SyncSession(stream, mirror, outbox, pingIntervalMillis = FOREVER, listener = listener).run()
            }
            runCurrent()
            stream.reply(helloAck(head = 2))
            runCurrent()
            stream.reply(batch(listOf(macChat("c1", seq = 1)), nextCursor = 1, hasMore = true))
            runCurrent()
            stream.reply(batch(listOf(macChat("c2", seq = 2)), nextCursor = 2, hasMore = false))
            runCurrent()
            // A live batch after the drain is heard too, but the drain hook does not run again.
            stream.reply(batch(listOf(macChat("c3", seq = 3)), nextCursor = 3, hasMore = false))
            runCurrent()

            assertEquals(listOf("remote:c1", "remote:c2", "drained:push=0", "remote:c3"), heard)
            val pushed =
                stream.onlySentOfType("push")["changes"]?.jsonArray?.map { it.jsonObject["id"]?.jsonPrimitive?.content }
            assertEquals(listOf("seeded"), pushed)
        }

    @Test
    fun `a failing listener does not end the session`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val listener =
                object : SyncSessionListener {
                    override suspend fun onRemote(change: SyncChange): Unit = throw java.io.IOException("disk")

                    override suspend fun afterDrain(): Unit = throw java.io.IOException("disk")
                }
            val stream = FakeSyncStream()
            backgroundScope.launch {
                SyncSession(stream, mirror, SyncOutbox(mirror), pingIntervalMillis = FOREVER, listener = listener).run()
            }
            drain(stream)

            stream.reply(batch(listOf(macChat("live", seq = 9)), nextCursor = 9, hasMore = false))
            runCurrent()

            assertEquals(listOf("live"), mirror.snapshot.value.live(SyncEntity.Chat).map { it.id })
        }

    @Test
    fun `more than 500 dirty records go out in pushes of at most 500, each after the previous ack`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            repeat(1_200) { i -> outbox.write(localChat("local-$i", updatedAt = 10L + i)) }
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            drain(stream)

            var seq = 0L
            repeat(3) { round ->
                val pushes = stream.sentOfType("push")
                assertEquals("push ${round + 1} waits for the previous ack", round + 1, pushes.size)
                val changes = pushes.last()["changes"]?.jsonArray.orEmpty()
                val ids = changes.map { it.jsonObject["id"]?.jsonPrimitive?.content }
                assertEquals(if (round < 2) 500 else 200, ids.size)
                stream.reply(
                    buildJsonObject {
                        put("type", "push_ack")
                        putJsonArray("results") {
                            ids.forEach { id ->
                                add(
                                    buildJsonObject {
                                        put("id", id)
                                        put("status", "applied")
                                        put("seq", ++seq)
                                    },
                                )
                            }
                        }
                    },
                )
                runCurrent()
            }

            assertEquals(3, stream.sentOfType("push").size)
            assertTrue(mirror.pending().isEmpty())
        }

    @Test
    fun `a push whose ack was lost is cleared by the same record in the next drain, not pushed forever`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            // A seeded record already carries this phone's writer id, so the Mac's copy of
            // it ties under LWW rather than beating a blank writer.
            val pushed = localChat("c1", updatedAt = 9).copy(updatedBy = "phone-endpoint")
            assertTrue(outbox.seed(pushed))

            // The Mac applies the push, but the link drops before its push_ack arrives.
            val first = FakeSyncStream()
            backgroundScope.launch { session(first, mirror, outbox).run() }
            drain(first)
            assertEquals(1, first.sentOfType("push").size)
            first.endOfStream()
            runCurrent()

            // Reconnect: the drain carries the very record the phone pushed, with its seq.
            val second = FakeSyncStream()
            backgroundScope.launch { session(second, mirror, outbox).run() }
            runCurrent()
            second.reply(helloAck(head = 12))
            runCurrent()
            second.reply(batch(listOf(pushed.copy(seq = 12)), nextCursor = 12, hasMore = false))
            runCurrent()
            // Answer any push the way the Mac does when it already holds the record: stale,
            // with that same record as the winner.
            repeat(3) {
                second.sentOfType("push").drop(it).forEach { push -> second.reply(staleSelfAck(push)) }
                runCurrent()
            }

            assertTrue("re-pushed ${second.sentOfType("push").size} times", second.sentOfType("push").size <= 1)
            assertTrue(mirror.pending().isEmpty())
            assertEquals(12L, mirror.snapshot.value.records.getValue("c1").change.seq)
        }

    @Test
    fun `a stale ack whose winner is the pushed record itself clears it and does not resend`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            assertTrue(outbox.seed(localChat("c1", updatedAt = 9).copy(updatedBy = "phone-endpoint")))
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            drain(stream)

            stream.reply(staleSelfAck(stream.onlySentOfType("push"), seq = 12))
            runCurrent()

            assertEquals(1, stream.sentOfType("push").size)
            assertTrue(mirror.pending().isEmpty())
        }

    @Test
    fun `an ack that leaves a record unresolved does not cause a second immediate push`() =
        runTest {
            val unresolving =
                mapOf(
                    "stale without a winner" to
                        buildJsonObject {
                            put("id", "c1")
                            put("status", "stale")
                        },
                    "applied without a seq" to
                        buildJsonObject {
                            put("id", "c1")
                            put("status", "applied")
                        },
                    "an unknown status" to
                        buildJsonObject {
                            put("id", "c1")
                            put("status", "deferred")
                        },
                    "a result with no id" to
                        buildJsonObject {
                            put("status", "applied")
                            put("seq", 5)
                        },
                )
            unresolving.forEach { (case, result) ->
                val mirror = InMemorySyncMirror()
                val outbox = SyncOutbox(mirror)
                outbox.write(localChat("c1", updatedAt = 9))
                val stream = FakeSyncStream()
                val job = backgroundScope.launch { session(stream, mirror, outbox).run() }
                drain(stream)

                stream.reply(pushAck(result))
                runCurrent()
                assertEquals("$case: an immediate re-push", 1, stream.sentOfType("push").size)

                // The next local write goes out, so the record is not stranded for good.
                outbox.write(localChat("c2", updatedAt = 10))
                runCurrent()
                val pushes = stream.sentOfType("push")
                assertEquals("$case: the next write must be pushed", 2, pushes.size)
                assertTrue(case, "c2" in pushedIds(pushes.last()))
                job.cancel()
            }
        }

    @Test
    fun `a push_ack with no push in flight does not let a second push out before the first is answered`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            outbox.write(localChat("c1", updatedAt = 9))
            val stream = FakeSyncStream()
            backgroundScope.launch { session(stream, mirror, outbox).run() }
            drain(stream)
            val applied =
                pushAck(
                    buildJsonObject {
                        put("id", "c1")
                        put("status", "applied")
                        put("seq", 1)
                    },
                )
            stream.reply(applied)
            runCurrent()
            // A duplicate of that ack, answering a push that is no longer in flight.
            stream.reply(applied)
            runCurrent()
            assertTrue(mirror.pending().isEmpty())

            outbox.write(localChat("c2", updatedAt = 10))
            runCurrent()
            assertEquals(2, stream.sentOfType("push").size)
            outbox.write(localChat("c3", updatedAt = 11))
            runCurrent()
            assertEquals("push 2 is still unanswered", 2, stream.sentOfType("push").size)

            stream.reply(
                pushAck(
                    buildJsonObject {
                        put("id", "c2")
                        put("status", "applied")
                        put("seq", 2)
                    },
                ),
            )
            runCurrent()
            val pushes = stream.sentOfType("push")
            assertEquals(3, pushes.size)
            assertEquals(listOf("c3"), pushedIds(pushes.last()))
        }

    private fun pushAck(vararg results: JsonObject) =
        buildJsonObject {
            put("type", "push_ack")
            putJsonArray("results") { results.forEach { add(it) } }
        }

    /** The Mac's answer to a push of records it already holds: stale, each its own winner. */
    private fun staleSelfAck(
        push: JsonObject,
        seq: Long = 12,
    ) = pushAck(
        *push["changes"]
            ?.jsonArray
            .orEmpty()
            .map { change ->
                buildJsonObject {
                    put("id", change.jsonObject["id"]?.jsonPrimitive?.content)
                    put("status", "stale")
                    put("winner", JsonObject(change.jsonObject + ("seq" to JsonPrimitive(seq))))
                }
            }.toTypedArray(),
    )

    private fun pushedIds(push: JsonObject): List<String?> =
        push["changes"]?.jsonArray.orEmpty().map { it.jsonObject["id"]?.jsonPrimitive?.content }

    /** Walk a fresh session through its handshake and empty drain. */
    private fun kotlinx.coroutines.test.TestScope.drain(stream: FakeSyncStream) {
        runCurrent()
        stream.reply(helloAck(head = 0))
        runCurrent()
        stream.reply(batch(emptyList(), nextCursor = 0, hasMore = false))
        runCurrent()
    }

    private fun session(
        stream: FakeSyncStream,
        mirror: SyncMirror,
        outbox: SyncOutbox = SyncOutbox(mirror),
        pingInterval: Long = FOREVER,
    ) = SyncSession(stream, mirror, outbox, pingIntervalMillis = pingInterval, now = { 1L })

    private fun helloAck(
        head: Long,
        fullResync: Boolean = false,
        epoch: String = "0190c0",
    ) = buildJsonObject {
        put("type", "hello_ack")
        put("protocol_version", SYNC_PROTOCOL_VERSION)
        put("device_id", "mac-endpoint")
        put("epoch", epoch)
        put("full_resync", fullResync)
        put("head", head)
    }

    private fun batch(
        changes: List<SyncChange>,
        nextCursor: Long,
        hasMore: Boolean,
    ) = buildJsonObject {
        put("type", "batch")
        putJsonArray("changes") { changes.forEach { add(it.toWire()) } }
        put("next_cursor", nextCursor)
        put("has_more", hasMore)
    }

    private fun macChat(
        id: String,
        seq: Long,
        updatedAt: Long = seq,
    ) = SyncChange(
        entity = SyncEntity.Chat,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = "mac-endpoint",
        seq = seq,
        fields = chatFields("Chat $id", updatedAt),
    )

    private fun localChat(
        id: String,
        updatedAt: Long,
    ) = SyncChange(
        entity = SyncEntity.Chat,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = "",
        fields = chatFields("Local", updatedAt),
    )

    private fun chatFields(
        title: String,
        createdAt: Long,
    ): JsonObject =
        buildJsonObject {
            put("project_id", null as String?)
            put("title", title)
            put("created_at", createdAt)
        }

    private companion object {
        /** A keepalive interval no test advances to, for the tests that are not about it. */
        const val FOREVER = 1_000_000_000L
    }
}
