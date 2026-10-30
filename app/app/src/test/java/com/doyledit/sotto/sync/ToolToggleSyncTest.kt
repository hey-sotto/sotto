// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import com.doyledit.sotto.tools.ToolPolicyStore
import com.doyledit.sotto.tools.ToolPolicyWriteThrough
import com.doyledit.sotto.tools.ToolToggle
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * Tool toggles reconcile both ways between the phone's DataStore and the sync mirror
 * (docs/specs/sync.md section 7.4): after a drain the phone seeds its own toggles into the
 * outbox, and a winning Mac record is applied to the store, so both sides settle on the
 * newest edit and the first sync is the union of both sides. Runs a real Preferences
 * DataStore over a temp file on real dispatchers, like the store's own tests.
 */
class ToolToggleSyncTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val job = SupervisorJob()
    private val scope = CoroutineScope(job + Dispatchers.IO)

    @After
    fun tearDown() =
        runBlocking {
            job.cancelAndJoin()
        }

    private fun store(
        clock: () -> Long = { 0L },
        writeThrough: ToolPolicyWriteThrough = ToolPolicyWriteThrough.NONE,
        file: File = File(tmp.newFolder(), ToolPolicyStore.FILE_NAME),
    ): ToolPolicyStore =
        ToolPolicyStore(
            PreferenceDataStoreFactory.create(scope = scope) { file },
            scope,
            writeThrough = writeThrough,
            now = clock,
        )

    private fun sync(
        store: ToolPolicyStore,
        mirror: SyncMirror,
        outbox: SyncOutbox = SyncOutbox(mirror) { PHONE },
    ) = ToolToggleSync(store, mirror, outbox) { PHONE }

    @Test
    fun firstSyncIsUnion() =
        runBlocking {
            val store = store(clock = { 1_000L })
            store.setEnabled("send_sms", true)
            val mirror = InMemorySyncMirror()
            // The drain brought the owner's July rows from the Mac.
            mirror.applyBatch(
                listOf(macToggle("web_search", true, 500L, seq = 1), macToggle("set_timer", true, 600L, seq = 2)),
                nextCursor = 2,
            )

            sync(store, mirror).afterDrain()

            assertEquals(setOf("send_sms", "web_search", "set_timer"), store.current().filterValues { it.enabled }.keys)
            assertEquals(listOf("tool:global:send_sms"), mirror.pending().map { it.id })
            val seeded = mirror.pending().single()
            assertEquals(1_000L, seeded.updatedAt)
            assertEquals(true, seeded.fields?.get("enabled")?.jsonPrimitive?.booleanOrNull)
        }

    @Test
    fun afterDrainSkipsToolsAlreadyInSync() =
        runBlocking {
            val store = store()
            store.applyRemote(ToolToggle("send_sms", true, 700L, "always"))
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(listOf(macToggle("send_sms", true, 700L, seq = 1, confirm = "always")), nextCursor = 1)

            sync(store, mirror).afterDrain()

            assertTrue(mirror.pending().isEmpty())
            assertEquals(ToolToggle("send_sms", true, 700L, "always"), store.current()["send_sms"])
        }

    @Test
    fun olderRemoteDoesNotOverrideNewerLocal() =
        runBlocking {
            val store = store(clock = { 500L })
            store.setEnabled("send_sms", true)
            val mirror = InMemorySyncMirror()
            val older = macToggle("send_sms", false, 400L, seq = 1)
            mirror.applyBatch(listOf(older), nextCursor = 1)

            val sync = sync(store, mirror)
            sync.onRemote(older)

            assertEquals(ToolToggle("send_sms", true, 500L), store.current()["send_sms"])
            assertTrue(store.isEnabledEventually("send_sms"))

            // And the seed then hands the newer local edit to the Mac.
            sync.afterDrain()
            val pushed = mirror.pending().single()
            assertEquals(500L, pushed.updatedAt)
            assertEquals(true, pushed.fields?.get("enabled")?.jsonPrimitive?.booleanOrNull)
        }

    @Test
    fun remoteOffAppliesWhenNewer() =
        runBlocking {
            val store = store(clock = { 500L })
            store.setEnabled("send_sms", true)
            withTimeout(WAIT) { store.enabledTools.first { "send_sms" in it } }
            val mirror = InMemorySyncMirror()
            val newer = macToggle("send_sms", false, 600L, seq = 1, confirm = "never")
            mirror.applyBatch(listOf(newer), nextCursor = 1)

            val sync = sync(store, mirror)
            sync.onRemote(newer)

            assertEquals(ToolToggle("send_sms", false, 600L, "never"), store.current()["send_sms"])
            withTimeout(WAIT) { store.enabledTools.first { "send_sms" !in it } }
            assertFalse(store.isEnabled("send_sms"))
            // The phone now agrees with the Mac, so the seed has nothing to send back.
            sync.afterDrain()
            assertTrue(mirror.pending().isEmpty())
        }

    @Test
    fun anEqualClockTieBreaksOnTheWriter() =
        runBlocking {
            val store = store(clock = { 500L })
            store.setEnabled("send_sms", true)
            val mirror = InMemorySyncMirror()
            // Same millisecond: the higher updated_by wins (sync.md 4.1). "zzz" sorts above PHONE.
            val tie = macToggle("send_sms", false, 500L, seq = 1).copy(updatedBy = "zzz-mac")
            mirror.applyBatch(listOf(tie), nextCursor = 1)

            sync(store, mirror).onRemote(tie)

            assertEquals(false, store.current()["send_sms"]?.enabled)
        }

    @Test
    fun aRemoteRecordThatLostInTheMirrorIsNotApplied() =
        runBlocking {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror) { PHONE }
            // Wired the way production is: a local edit lands in the store and in the mirror.
            val store = store(clock = { 900L }, writeThrough = SyncToolPolicyWriteThrough(outbox))
            // The mirror holds a Mac row the store has not applied yet, so the local edit made
            // on top of it is nudged past it in the mirror (t=951) while the store keeps t=900.
            mirror.applyBatch(listOf(macToggle("send_sms", true, 950L, seq = 1)), nextCursor = 1)
            store.setEnabled("send_sms", false)
            val older = macToggle("send_sms", true, 920L, seq = 2)
            mirror.applyBatch(listOf(older), nextCursor = 2)

            // t=920 beats the store's t=900, but it lost to the user's t=951 in the mirror.
            sync(store, mirror, outbox).onRemote(older)

            assertEquals(false, store.current()["send_sms"]?.enabled)
        }

    @Test
    fun projectScopeRecordsAreIgnored() =
        runBlocking {
            val store = store()
            val mirror = InMemorySyncMirror()
            val projectId = "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f"
            val global = macToggle("send_sms", true, 600L, seq = 1)
            val project =
                global.copy(
                    id = toolToggleId(projectId, "send_sms"),
                    fields = JsonObject(global.fields.orEmpty() + ("scope" to JsonPrimitive(projectId))),
                )
            mirror.applyBatch(listOf(project), nextCursor = 1)

            val sync = sync(store, mirror)
            sync.onRemote(project)
            sync.afterDrain()

            assertNull(store.current()["send_sms"])
            assertTrue(mirror.pending().isEmpty())
        }

    @Test
    fun remoteConfirmIsNormalized() =
        runBlocking {
            val store = store()
            val mirror = InMemorySyncMirror()
            val odd = macToggle("place_call", true, 600L, seq = 1, confirm = "sometimes")
            val kept = macToggle("send_sms", true, 600L, seq = 2, confirm = "always")
            mirror.applyBatch(listOf(odd, kept), nextCursor = 2)

            val sync = sync(store, mirror)
            sync.onRemote(odd)
            sync.onRemote(kept)

            assertEquals("default", store.current()["place_call"]?.confirm)
            assertEquals("always", store.current()["send_sms"]?.confirm)
        }

    @Test
    fun aDeleteOrNonToggleRecordIsIgnored() =
        runBlocking {
            val store = store()
            val mirror = InMemorySyncMirror()
            val sync = sync(store, mirror)

            sync.onRemote(
                SyncChange(SyncEntity.ToolToggle, "tool:global:send_sms", SyncOp.Delete, 600L, "mac-endpoint", seq = 1),
            )
            sync.onRemote(
                SyncChange(SyncEntity.Chat, "c1", SyncOp.Upsert, 600L, "mac-endpoint", seq = 2, JsonObject(emptyMap())),
            )

            assertTrue(store.current().isEmpty())
        }

    /**
     * Review focus 1: a toggle flipped while the Mac is unreachable wins after the link
     * returns, and an older Mac edit never overwrites it. Runs the whole session over a fake
     * stream, twice: once with the edit still dirty in the mirror, and once after a relaunch
     * emptied the in-memory mirror, where only the seed can carry the edit to the Mac.
     */
    @Test
    fun offlineToggleWinsAfterReconnect() =
        runBlocking {
            var clock = 100L
            val file = File(tmp.newFolder(), ToolPolicyStore.FILE_NAME)
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror) { PHONE }
            val store = store(clock = { clock }, writeThrough = SyncToolPolicyWriteThrough(outbox), file = file)
            // In sync before the link drops: the Mac's row says on at t=100.
            val synced = macToggle("send_sms", true, 100L, seq = 1)
            mirror.applyBatch(listOf(synced), nextCursor = 1)
            store.applyRemote(ToolToggle("send_sms", true, 100L))

            // Offline: the owner switches it off at t=300. Meanwhile the Mac took an older
            // edit (t=200, still on) that the phone has not seen.
            clock = 300L
            store.setEnabled("send_sms", false)
            val olderMacEdit = macToggle("send_sms", true, 200L, seq = 2)

            // Reconnect with the dirty edit still in the mirror.
            val pushed = reconnect(store, mirror, outbox, olderMacEdit, cursorBefore = 1)
            assertEquals(false, pushed["fields"]?.jsonObject?.get("enabled")?.jsonPrimitive?.booleanOrNull)
            assertEquals(300L, pushed["updated_at"]?.jsonPrimitive?.longOrNull)
            assertEquals(ToolToggle("send_sms", false, 300L), store.current()["send_sms"])

            // Relaunch: the in-memory mirror starts empty, so the dirty record is gone and the
            // drain backfills the older Mac edit from cursor 0. The seed still sends the off.
            val freshMirror = InMemorySyncMirror()
            val freshOutbox = SyncOutbox(freshMirror) { PHONE }
            val repushed = reconnect(store, freshMirror, freshOutbox, olderMacEdit, cursorBefore = 0)
            assertEquals(false, repushed["fields"]?.jsonObject?.get("enabled")?.jsonPrimitive?.booleanOrNull)
            assertEquals(300L, repushed["updated_at"]?.jsonPrimitive?.longOrNull)
            assertEquals(ToolToggle("send_sms", false, 300L), store.current()["send_sms"])
            assertFalse(store.isEnabled("send_sms"))
        }

    /**
     * Run one session that drains [macEdit] and return the tool_toggle the phone pushed. The
     * session runs on the calling (runBlocking) thread, so [FakeSyncStream.sent] is never read
     * while another thread appends to it.
     */
    private suspend fun CoroutineScope.reconnect(
        store: ToolPolicyStore,
        mirror: SyncMirror,
        outbox: SyncOutbox,
        macEdit: SyncChange,
        cursorBefore: Long,
    ): JsonObject {
        val stream = FakeSyncStream(deviceId = PHONE)
        val session =
            SyncSession(stream, mirror, outbox, pingIntervalMillis = FOREVER, listener = sync(store, mirror, outbox))
        val running: Job = launch { session.run() }
        try {
            awaitSent(stream, "hello")
            assertEquals(cursorBefore, stream.onlySentOfType("hello")["cursor"]?.jsonPrimitive?.longOrNull)
            stream.reply(helloAck())
            stream.reply(batch(listOf(macEdit), nextCursor = macEdit.seq ?: 0L))
            awaitSent(stream, "push")
            return stream
                .sentOfType("push")
                .flatMap { it["changes"]?.jsonArray.orEmpty() }
                .map { it.jsonObject }
                .last { it["id"]?.jsonPrimitive?.content == "tool:global:send_sms" }
        } finally {
            running.cancelAndJoin()
        }
    }

    private suspend fun awaitSent(
        stream: FakeSyncStream,
        type: String,
    ) = withTimeout(WAIT) {
        while (stream.sentOfType(type).isEmpty()) delay(POLL)
    }

    private suspend fun ToolPolicyStore.isEnabledEventually(tool: String): Boolean =
        withTimeout(WAIT) { enabledTools.first { tool in it } }.contains(tool)

    private fun helloAck() =
        buildJsonObject {
            put("type", "hello_ack")
            put("protocol_version", SYNC_PROTOCOL_VERSION)
            put("device_id", "mac-endpoint")
            put("epoch", "0190c0")
            put("full_resync", false)
            put("head", 2)
        }

    private fun batch(
        changes: List<SyncChange>,
        nextCursor: Long,
    ) = buildJsonObject {
        put("type", "batch")
        putJsonArray("changes") { changes.forEach { add(it.toWire()) } }
        put("next_cursor", nextCursor)
        put("has_more", false)
    }

    private fun macToggle(
        tool: String,
        enabled: Boolean,
        updatedAt: Long,
        seq: Long,
        confirm: String = "default",
    ) = SyncChange(
        entity = SyncEntity.ToolToggle,
        id = toolToggleId(SyncScope.GLOBAL, tool),
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = "mac-endpoint",
        seq = seq,
        fields =
            buildJsonObject {
                put("tool_id", tool)
                put("scope", SyncScope.GLOBAL)
                put("enabled", enabled)
                put("confirm", confirm)
            },
    )

    private companion object {
        /** This phone's endpoint id; it sorts above "mac-endpoint", so it wins an equal-clock tie. */
        const val PHONE = "phone-endpoint"
        const val WAIT = 30_000L
        const val POLL = 5L
        const val FOREVER = 1_000_000_000L
    }
}
