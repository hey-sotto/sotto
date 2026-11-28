// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val PEER = "peer-a"
private const val VERSION = 7

private class MemoryStore(var snapshot: OutboxSnapshot = OutboxSnapshot()) : LocalTurnStore {
    var cleared = 0

    override fun load() = snapshot

    override fun save(snapshot: OutboxSnapshot) {
        this.snapshot = snapshot
    }

    override fun clear() {
        snapshot = OutboxSnapshot()
        cleared++
    }
}

/** A store whose writes fail while [failing] is set, as a full disk or a Keystore fault does. */
private class FlakyStore : LocalTurnStore {
    var snapshot = OutboxSnapshot()
    var failing = false

    override fun load() = snapshot

    override fun save(snapshot: OutboxSnapshot) {
        check(!failing) { "disk full" }
        this.snapshot = snapshot
    }

    override fun clear() {
        snapshot = OutboxSnapshot()
    }
}

private class Sent(val headers: Map<String, String>, val body: JsonObject, val peer: String?) {
    val turnId get() = body["turn_id"]!!.jsonPrimitive.content
}

private class FakeTransport(var answer: suspend (Sent) -> LocalTurnReply) : LocalTurnTransport {
    val sent = mutableListOf<Sent>()
    var inFlight = 0
    var maxInFlight = 0

    override suspend fun post(request: LocalTurnRequest): LocalTurnReply {
        val call = Sent(request.headers, OutboxJson.parseToJsonElement(request.body).jsonObject, request.peer)
        sent += call
        inFlight++
        maxInFlight = maxOf(maxInFlight, inFlight)
        try {
            return answer(call)
        } finally {
            inFlight--
        }
    }
}

private fun reply(
    status: Int,
    body: String = "",
) = LocalTurnReply(status, body)

private fun stored(
    turn: String,
    chat: String? = null,
    project: String? = null,
) = reply(201, """{"turn_id":"$turn","chat_id":${json(chat)},"project_id":${json(project)}}""")

private fun json(value: String?) = value?.let { "\"$it\"" } ?: "null"

private fun error(
    status: Int,
    code: String,
) = reply(status, """{"error":{"code":"$code","message":"x"}}""")

@Suppress("LongParameterList") // one default per routing field a test may set
private fun turn(
    id: String,
    key: String = "k1",
    chat: String? = null,
    project: String? = null,
    wake: Boolean = false,
    peer: String? = PEER,
    tool: LocalTurnTool? = null,
) = QueuedLocalTurn(
    record = LocalTurnRecord("turn-$id", 1_762_450_123.4, "user $id", "reply $id", tool),
    key = key,
    chatId = chat,
    projectId = project,
    wake = wake,
    peer = peer,
)

@OptIn(ExperimentalCoroutinesApi::class)
class LocalTurnOutboxTest {
    private class Rig(
        val scope: TestScope,
        val store: LocalTurnStore = MemoryStore(),
        var peer: String? = PEER,
        var version: Int = VERSION,
        val cap: Int = LocalTurnOutbox.MAX_TURNS,
        answer: suspend (Sent) -> LocalTurnReply = { stored(it.turnId) },
    ) {
        val transport = FakeTransport(answer)
        val warnings = mutableListOf<String>()
        var outbox = build()

        fun build() =
            LocalTurnOutbox(
                store = store,
                transport = transport,
                peerId = { peer },
                appVersion = version,
                scope = CoroutineScope(SupervisorJob() + StandardTestDispatcher(scope.testScheduler)),
                io = StandardTestDispatcher(scope.testScheduler),
                log = { warnings += it },
                cap = cap,
            )

        /** A fresh instance over the same store, as after a process restart. */
        fun restart() {
            outbox = build()
        }

        suspend fun flushAll() {
            outbox.flush()
            scope.advanceUntilIdle()
        }
    }

    private fun TestScope.rig(
        cap: Int = LocalTurnOutbox.MAX_TURNS,
        store: LocalTurnStore = MemoryStore(),
        answer: suspend (Sent) -> LocalTurnReply = { stored(it.turnId) },
    ) = Rig(this, store, cap = cap, answer = answer)

    @Test
    fun aStoredRecordIsSentWithItsRoutingHeadersAndRemoved() =
        runTest {
            val rig = rig()
            val tool = LocalTurnTool("set_timer", "ok", buildJsonObject { put("duration_seconds", JsonPrimitive(300)) })
            rig.outbox.enqueue(turn("1", chat = "c1", project = "p1", wake = true, tool = tool))
            rig.flushAll()

            val call = rig.transport.sent.single()
            assertEquals("c1", call.headers["X-Sotto-Chat-Id"])
            assertEquals("p1", call.headers["X-Sotto-Project-Id"])
            assertEquals("wake", call.headers["X-Sotto-Origin"])
            assertEquals("turn-1", call.turnId)
            assertEquals("user 1", call.body["user"]!!.jsonPrimitive.content)
            assertEquals("set_timer", call.body["tool"]!!.jsonObject["name"]!!.jsonPrimitive.content)
            assertFalse(call.body.containsKey("chat_id"))
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun anUnroutedRecordSendsNoRoutingHeadersAndATimeRecordSendsANullTool() =
        runTest {
            val rig = rig()
            rig.outbox.enqueue(turn("1"))
            rig.flushAll()

            val call = rig.transport.sent.single()
            assertTrue(call.headers.keys.none { it.startsWith("X-Sotto-") })
            assertTrue(call.body.containsKey("tool"))
            assertNull(call.body["tool"]!!.let { if (it is JsonPrimitive && it.content == "null") null else it })
        }

    @Test
    fun recordsGoOldestFirstOneAtATime() =
        runTest {
            val gate = CompletableDeferred<Unit>()
            val rig =
                rig(answer = { call ->
                    if (call.turnId == "turn-1") gate.await()
                    stored(call.turnId)
                })
            rig.outbox.enqueue(turn("1"))
            rig.outbox.enqueue(turn("2"))
            rig.outbox.flush()
            runCurrent()

            assertEquals(listOf("turn-1"), rig.transport.sent.map { it.turnId })
            gate.complete(Unit)
            advanceUntilIdle()
            assertEquals(listOf("turn-1", "turn-2"), rig.transport.sent.map { it.turnId })
            assertEquals(1, rig.transport.maxInFlight)
        }

    @Test
    fun enqueueAndFlushNeverWaitOnARecordInFlight() =
        runTest {
            val gate = CompletableDeferred<Unit>()
            val rig =
                rig(answer = { call ->
                    gate.await()
                    stored(call.turnId)
                })
            rig.outbox.enqueue(turn("1"))
            rig.outbox.flush()
            runCurrent()

            // The first record is stuck on the wire; the caller still gets control straight back.
            rig.outbox.enqueue(turn("2"))
            rig.outbox.flush()
            runCurrent()
            assertEquals(2, rig.outbox.pending().size)
            gate.complete(Unit)
            advanceUntilIdle()
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun aGoneChatOrProjectDropsTheRecordAndTheQueueContinues() =
        runTest {
            val rig =
                rig(answer = { call ->
                    when (call.turnId) {
                        "turn-1" -> error(404, "chat_not_found")
                        "turn-2" -> error(404, "project_not_found")
                        else -> stored(call.turnId)
                    }
                })
            listOf("1", "2", "3").forEach { rig.outbox.enqueue(turn(it, key = "k$it")) }
            rig.flushAll()

            assertEquals(listOf("turn-1", "turn-2", "turn-3"), rig.transport.sent.map { it.turnId })
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun anyOther404AndA405KeepTheRecordAndStopUntilThePairingOrTheAppChanges() =
        runTest {
            listOf(reply(404, """{"detail":"Not Found"}"""), error(404, "not_found"), reply(405)).forEach { answer ->
                val rig = rig(answer = { answer })
                rig.outbox.enqueue(turn("1"))
                rig.outbox.enqueue(turn("2"))
                rig.flushAll()
                assertEquals(1, rig.transport.sent.size)
                assertEquals(2, rig.outbox.pending().size)

                // Stopped: another trigger sends nothing, even after a restart.
                rig.flushAll()
                rig.restart()
                rig.flushAll()
                assertEquals(1, rig.transport.sent.size)

                // An app update tries again.
                rig.version = VERSION + 1
                rig.transport.answer = { stored(it.turnId) }
                rig.restart()
                rig.flushAll()
                assertTrue(rig.outbox.pending().isEmpty())
            }
        }

    @Test
    fun aNewPairingTriesAgainAfterTheRouteWasMissing() =
        runTest {
            val rig = rig(answer = { reply(405) })
            rig.outbox.enqueue(turn("1", peer = null))
            rig.flushAll()
            assertEquals(1, rig.outbox.pending().size)
            assertEquals(PEER, rig.outbox.pending().single().peer)

            // The owner pairs another Mac: the old Mac's record never goes there, a new one does.
            rig.peer = "peer-b"
            rig.transport.answer = { stored(it.turnId) }
            rig.restart()
            rig.outbox.enqueue(turn("2", peer = null))
            rig.flushAll()

            assertEquals(listOf("turn-1", "turn-2"), rig.transport.sent.map { it.turnId })
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun anUnprocessableRecordIsDroppedWithAWarningThatCarriesNoText() =
        runTest {
            val rig =
                rig(answer = { call ->
                    if (call.turnId == "turn-1") error(422, "schema_validation") else stored(call.turnId)
                })
            rig.outbox.enqueue(turn("1"))
            rig.outbox.enqueue(turn("2"))
            rig.flushAll()

            assertEquals(2, rig.transport.sent.size)
            assertTrue(rig.outbox.pending().isEmpty())
            assertEquals(1, rig.warnings.size)
            assertTrue(rig.warnings.none { it.contains("user 1") || it.contains("reply 1") || it.contains("turn-1") })
        }

    @Test
    fun lockedBusyForbiddenOtherStatusAndTransportFailureKeepTheRecordAndStop() =
        runTest {
            val failures: List<suspend (Sent) -> LocalTurnReply> =
                listOf(
                    { error(503, "orchestrator_locked") },
                    { error(503, "rotation_in_progress") },
                    { error(403, "peer_header_required") },
                    { reply(500) },
                    { reply(400, """{"error":{"code":"invalid_origin"}}""") },
                    { throw java.io.IOException("link down") },
                )
            failures.forEach { fail ->
                val rig = rig(answer = fail)
                rig.outbox.enqueue(turn("1"))
                rig.outbox.enqueue(turn("2"))
                rig.flushAll()
                assertEquals(1, rig.transport.sent.size)
                assertEquals(2, rig.outbox.pending().size)

                // Not a stop for good: the next trigger tries again.
                rig.transport.answer = { stored(it.turnId) }
                rig.flushAll()
                assertTrue(rig.outbox.pending().isEmpty())
            }
        }

    @Test
    fun theOldestRecordsAreDroppedAndCountedWhenTheQueueIsFull() =
        runTest {
            val rig = rig(cap = 3)
            (1..5).forEach { rig.outbox.enqueue(turn("$it")) }

            assertEquals(listOf("turn-3", "turn-4", "turn-5"), rig.outbox.pending().map { it.record.turnId })
            assertEquals(2, rig.warnings.size)
            assertTrue(rig.warnings.all { it.contains("1") })
        }

    @Test
    fun theQueueSurvivesARestartInOrder() =
        runTest {
            val rig = rig()
            rig.outbox.enqueue(turn("1"))
            rig.outbox.enqueue(turn("2"))
            rig.restart()

            assertEquals(listOf("turn-1", "turn-2"), rig.outbox.pending().map { it.record.turnId })
            rig.flushAll()
            assertEquals(listOf("turn-1", "turn-2"), rig.transport.sent.map { it.turnId })
        }

    @Test
    fun anEchoedChatIdIsWrittenIntoTheRecordsStillQueuedForThatKey() =
        runTest {
            val rig =
                rig(answer = { call ->
                    when (call.turnId) {
                        "turn-1" -> stored("turn-1", chat = "chat-9", project = "proj-9")
                        else -> stored(call.turnId)
                    }
                })
            rig.outbox.enqueue(turn("1", key = "wake-session", wake = true))
            rig.outbox.enqueue(turn("2", key = "wake-session", wake = true))
            rig.outbox.enqueue(turn("3", key = "other"))
            rig.flushAll()

            assertNull(rig.transport.sent[0].headers["X-Sotto-Chat-Id"])
            assertEquals("chat-9", rig.transport.sent[1].headers["X-Sotto-Chat-Id"])
            assertEquals("proj-9", rig.transport.sent[1].headers["X-Sotto-Project-Id"])
            assertNull(rig.transport.sent[2].headers["X-Sotto-Chat-Id"])
        }

    @Test
    fun aCompletionBindingIsWrittenIntoTheRecordsStillQueuedForThatKey() =
        runTest {
            val rig = rig()
            rig.outbox.enqueue(turn("1", key = "conv"))
            rig.outbox.enqueue(turn("2", key = "conv", chat = "old", project = "p-old"))
            rig.outbox.enqueue(turn("3", key = "elsewhere"))
            rig.outbox.bind("conv", "chat-from-mac", "proj-from-mac")

            val queued = rig.outbox.pending()
            assertEquals("chat-from-mac", queued[0].chatId)
            assertEquals("proj-from-mac", queued[0].projectId)
            // A record that already names a chat keeps it: a key names one chat.
            assertEquals("old", queued[1].chatId)
            assertNull(queued[2].chatId)
        }

    @Test
    fun aBindingWithNoChatIdChangesNothing() =
        runTest {
            val rig = rig()
            rig.outbox.enqueue(turn("1", key = "conv"))
            rig.outbox.bind("conv", null, "proj")
            assertNull(rig.outbox.pending().single().chatId)
        }

    @Test
    fun aRecordMadeUnderAnotherMacIsDroppedNotSent() =
        runTest {
            val rig = rig()
            rig.outbox.enqueue(turn("1", peer = "peer-old"))
            rig.outbox.enqueue(turn("2"))
            rig.flushAll()

            assertEquals(listOf("turn-2"), rig.transport.sent.map { it.turnId })
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun nothingIsSentWhileUnpaired() =
        runTest {
            val rig = rig()
            rig.peer = null
            rig.outbox.enqueue(turn("1"))
            rig.flushAll()
            assertTrue(rig.transport.sent.isEmpty())
            assertEquals(1, rig.outbox.pending().size)
        }

    @Test
    fun aRecordMadeWhileUnpairedIsDroppedNotKeptForTheNextMac() =
        runTest {
            val rig = rig()
            rig.peer = null
            rig.outbox.enqueue(turn("1", peer = null))
            assertTrue(rig.outbox.pending().isEmpty())

            rig.peer = "peer-b"
            rig.flushAll()
            assertTrue(rig.transport.sent.isEmpty())
        }

    @Test
    fun aStoredRecordWithNoPeerIsDroppedAtDrainNotSent() =
        runTest {
            val store = MemoryStore(OutboxSnapshot(turns = listOf(turn("1", peer = null), turn("2"))))
            val rig = rig(store = store)
            rig.flushAll()

            assertEquals(listOf("turn-2"), rig.transport.sent.map { it.turnId })
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun eachSendNamesTheMacTheRecordWasMadeFor() =
        runTest {
            val rig = rig()
            rig.outbox.enqueue(turn("1"))
            rig.flushAll()
            assertEquals(PEER, rig.transport.sent.single().peer)
        }

    @Test
    fun clearEmptiesTheQueueTheStoreAndTheStopState() =
        runTest {
            val store = MemoryStore()
            val rig = rig(store = store, answer = { reply(405) })
            rig.outbox.enqueue(turn("1"))
            rig.flushAll()
            assertEquals(1, rig.outbox.pending().size)

            rig.outbox.clear()
            assertTrue(rig.outbox.pending().isEmpty())
            assertEquals(OutboxSnapshot(), store.snapshot)
            rig.restart()
            assertTrue(rig.outbox.pending().isEmpty())
        }

    @Test
    fun aRecordInFlightWhenTheQueueIsClearedDoesNotComeBack() =
        runTest {
            val gate = CompletableDeferred<Unit>()
            // A 405 would halt the flusher if the answer were applied to the cleared queue.
            val store = MemoryStore()
            val rig =
                rig(
                    store = store,
                    answer = { call ->
                        gate.await()
                        reply(405).also { check(call.turnId.isNotEmpty()) }
                    },
                )
            rig.outbox.enqueue(turn("1"))
            rig.outbox.flush()
            runCurrent()
            rig.outbox.clear()
            gate.complete(Unit)
            advanceUntilIdle()

            assertTrue(rig.outbox.pending().isEmpty())
            assertNull(store.snapshot.halted)
        }

    @Test
    fun newKeysAreDistinct() =
        runTest {
            val rig = rig()
            assertTrue(rig.outbox.newKey() != rig.outbox.newKey())
        }

    @Test
    fun aFailedSaveDropsTheRecordAndLeavesMemoryAndFileAlike() =
        runTest {
            val store = FlakyStore()
            val rig = rig(store = store, answer = { error("link down") })
            store.failing = true
            val fault = runCatching { rig.outbox.enqueue(turn("1")) }.exceptionOrNull()
            assertTrue(fault is IllegalStateException)
            assertTrue(rig.outbox.pending().isEmpty())

            store.failing = false
            rig.outbox.enqueue(turn("2"))
            assertEquals(listOf("turn-2"), rig.outbox.pending().map { it.record.turnId })
            assertEquals(listOf("turn-2"), store.snapshot.turns.map { it.record.turnId })
        }

    @Test
    fun aSaveFaultWhileSettlingDoesNotKillTheFlusher() =
        runTest {
            val store = FlakyStore()
            val rig = rig(store = store)
            rig.outbox.enqueue(turn("1"))
            store.failing = true
            rig.flushAll()
            assertEquals(1, rig.transport.sent.size)
            assertEquals(1, rig.outbox.pending().size)

            store.failing = false
            rig.flushAll()
            assertEquals(2, rig.transport.sent.size)
            assertTrue(rig.outbox.pending().isEmpty())
        }
}
