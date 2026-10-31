// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The mirror's last-write-wins apply, cursor atomicity, dirty tracking, and full-resync
 * swap (docs/specs/sync.md sections 4.1, 5.2, 5.4 and 5.6). `test:ci`: no transport.
 */
class InMemorySyncMirrorTest {
    @Test
    fun `an applied batch stores its records and advances the cursor`() =
        runTest {
            val mirror = InMemorySyncMirror()

            mirror.applyBatch(listOf(chat("c1", title = "Planning", seq = 7)), nextCursor = 7)

            assertEquals(7L, mirror.cursor())
            assertEquals(1, mirror.snapshot.value.live(SyncEntity.Chat).size)
            assertEquals("Planning", title(mirror, "c1"))
        }

    @Test
    fun `a losing record does not overwrite the stored one`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(listOf(chat("c1", title = "Newer", updatedAt = 20, seq = 2)), nextCursor = 2)

            mirror.applyBatch(listOf(chat("c1", title = "Older", updatedAt = 10, seq = 3)), nextCursor = 3)

            assertEquals("Newer", title(mirror, "c1"))
            assertEquals(3L, mirror.cursor())
        }

    @Test
    fun `a tombstone removes the row from the live view`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(listOf(chat("c1", updatedAt = 1, seq = 1)), nextCursor = 1)

            mirror.applyBatch(
                listOf(
                    SyncChange(SyncEntity.Chat, "c1", SyncOp.Delete, updatedAt = 2, updatedBy = "mac", seq = 2),
                ),
                nextCursor = 2,
            )

            assertTrue(mirror.snapshot.value.live(SyncEntity.Chat).isEmpty())
        }

    @Test
    fun `a local write is dirty until it is acknowledged`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val pushed = chat("c1", title = "Local", updatedAt = 5)

            mirror.record(pushed)

            assertEquals(listOf("c1"), mirror.pending().map { it.id })

            mirror.markApplied(pushed, seq = 44)

            assertTrue(mirror.pending().isEmpty())
            assertEquals(44L, mirror.snapshot.value.records.getValue("c1").change.seq)
        }

    @Test
    fun `an edit made while a push was in flight stays dirty`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val pushed = chat("c1", title = "First", updatedAt = 5)
            mirror.record(pushed)
            mirror.record(chat("c1", title = "Second", updatedAt = 6))

            mirror.markApplied(pushed, seq = 44)

            assertEquals(listOf("c1"), mirror.pending().map { it.id })
            assertEquals("Second", title(mirror, "c1"))
        }

    @Test
    fun `a second local write in the same millisecond still replaces the first`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.record(chat("c1", title = "First", updatedAt = 5))

            mirror.record(chat("c1", title = "Second", updatedAt = 5))

            assertEquals("Second", title(mirror, "c1"))
            assertEquals(6L, mirror.pending().single().updatedAt)
        }

    @Test
    fun `an ack stores the record as it was pushed, writer id and all`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val authored = chat("c1", title = "Local", updatedAt = 5).copy(updatedBy = "")
            mirror.record(authored)

            mirror.markApplied(authored.copy(updatedBy = "phone-endpoint"), seq = 7)

            val stored = mirror.snapshot.value.records.getValue("c1").change
            assertEquals("phone-endpoint", stored.updatedBy)
            assertEquals(7L, stored.seq)
        }

    @Test
    fun `a stale push is overwritten by the winner the Mac returned`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.record(chat("c1", title = "Local", updatedAt = 5))

            mirror.overwrite(chat("c1", title = "Mac wins", updatedAt = 9, seq = 51))

            assertEquals("Mac wins", title(mirror, "c1"))
            assertTrue(mirror.pending().isEmpty())
            // Seqs 1 to 50 have not been delivered, so the winner cannot move the cursor.
            assertEquals(0L, mirror.cursor())
        }

    @Test
    fun `a stale winner above an undelivered seq leaves the cursor for the batch to move`() =
        runTest {
            // The cursor promises every seq up to it is applied. A live batch carrying seq 11 is
            // still in flight when the push_ack hands back a winner at seq 12: jumping to 12
            // would make the next session pull from 12 and never see 11.
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(emptyList(), nextCursor = 10)
            mirror.record(chat("c1", title = "Local", updatedAt = 5))

            mirror.overwrite(chat("c1", title = "Mac wins", updatedAt = 9, seq = 12))

            assertEquals("Mac wins", title(mirror, "c1"))
            assertEquals(10L, mirror.cursor())

            mirror.applyBatch(listOf(chat("c2", title = "In flight", updatedAt = 8, seq = 11)), nextCursor = 12)

            assertEquals("In flight", title(mirror, "c2"))
            assertEquals(12L, mirror.cursor())
        }

    @Test
    fun `a stale winner at the seq right after the cursor advances it`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(emptyList(), nextCursor = 11)
            mirror.record(chat("c1", title = "Local", updatedAt = 5))

            mirror.overwrite(chat("c1", title = "Mac wins", updatedAt = 9, seq = 12))

            assertEquals(12L, mirror.cursor())
        }

    @Test
    fun `a drained record identical to a dirty local one clears it and adopts its seq`() =
        runTest {
            // A push the Mac applied whose ack was lost: the phone still holds it dirty, and
            // the next drain carries the very same record back with its seq. It ties under
            // LWW, so only an identity check can tell the phone the push already landed.
            val mirror = InMemorySyncMirror()
            val pushed = chat("c1", title = "Local", updatedAt = 5).copy(updatedBy = "phone")
            assertTrue(mirror.seed(pushed))

            mirror.applyBatch(listOf(pushed.copy(seq = 12)), nextCursor = 12)

            assertTrue(mirror.pending().isEmpty())
            assertEquals(12L, mirror.snapshot.value.records.getValue("c1").change.seq)
        }

    @Test
    fun `a stale winner identical to the dirty record clears it`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val pushed = chat("c1", title = "Local", updatedAt = 5).copy(updatedBy = "phone")
            assertTrue(mirror.seed(pushed))

            mirror.overwrite(pushed.copy(seq = 12))

            assertTrue(mirror.pending().isEmpty())
            assertEquals(12L, mirror.snapshot.value.records.getValue("c1").change.seq)
            assertEquals("seq 12 is not the next one after an empty cursor", 0L, mirror.cursor())
        }

    @Test
    fun `a tied record that differs from the dirty one leaves it dirty`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val local = chat("c1", title = "Local", updatedAt = 5).copy(updatedBy = "phone")
            assertTrue(mirror.seed(local))

            // Same clock and writer, other content: not the push coming back, so not adopted.
            mirror.applyBatch(listOf(local.copy(seq = 12, fields = chat("c1", title = "Other").fields)), 12)
            mirror.overwrite(local.copy(seq = 13, updatedBy = "mac"))

            assertEquals(listOf(local), mirror.pending())
        }

    @Test
    fun `a rejected push is dead-lettered and not retried`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val pushed = chat("c1", updatedAt = 5)
            mirror.record(pushed)

            mirror.deadLetter(pushed, reason = "bad id")

            assertTrue(mirror.pending().isEmpty())
            assertEquals("bad id", mirror.snapshot.value.deadLetters.single().reason)
        }

    @Test
    fun `a stray rejection of an older edit does not dead-letter a newer one`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val pushed = chat("c1", title = "First", updatedAt = 5)
            mirror.record(pushed)
            // The user edits again while the first push is in flight.
            mirror.record(chat("c1", title = "Second", updatedAt = 6))

            mirror.deadLetter(pushed, reason = "rejected")

            assertTrue(mirror.snapshot.value.deadLetters.isEmpty())
            assertEquals("Second", title(mirror, "c1"))
            assertEquals(listOf("c1"), mirror.pending().map { it.id })
        }

    @Test
    fun `a full resync replaces the mirror and keeps unpushed local writes`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(listOf(chat("stale", seq = 3)), nextCursor = 3)
            mirror.record(chat("local", updatedAt = 8))

            mirror.replaceAll(listOf(chat("fresh", seq = 2)), nextCursor = 2, epoch = "e2")

            assertNull(mirror.snapshot.value.records["stale"])
            assertEquals(2L, mirror.cursor())
            assertEquals("e2", mirror.epoch())
            // The local write was never pushed, so dropping it would silently lose the edit.
            assertEquals(listOf("local"), mirror.pending().map { it.id })
        }

    @Test
    fun `a seed is recorded dirty only when it wins, and is never nudged past a newer record`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.record(chat("c1", title = "Tapped", updatedAt = 400).copy(updatedBy = "phone"))

            // An older value read before the tap must not be stamped over it.
            val stale = mirror.seed(chat("c1", title = "Read earlier", updatedAt = 300).copy(updatedBy = "phone"))
            val fresh = mirror.seed(chat("c2", title = "New", updatedAt = 5).copy(updatedBy = "phone"))

            assertEquals(false, stale)
            assertEquals(true, fresh)
            assertEquals("Tapped", title(mirror, "c1"))
            assertEquals(400L, mirror.snapshot.value.records.getValue("c1").change.updatedAt)
            assertEquals(listOf("c1", "c2"), mirror.pending().map { it.id }.sorted())
        }

    @Test
    fun `a reset keeps only the named dirty records and drops the rest, the cursor and the dead letters`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(listOf(chat("mac", seq = 4)), nextCursor = 4)
            mirror.rememberEpoch("e1")
            mirror.record(chat("keep", updatedAt = 5))
            mirror.record(chat("drop", updatedAt = 6))
            val letter = chat("letter", updatedAt = 7)
            mirror.record(letter)
            mirror.deadLetter(letter, "rejected")

            mirror.reset(keepDirty = setOf("keep", "mac"))

            // "mac" is not dirty, so naming it keeps nothing.
            assertEquals(listOf("keep"), mirror.snapshot.value.records.keys.toList())
            assertEquals(listOf("keep"), mirror.pending().map { it.id })
            assertEquals(0L, mirror.cursor())
            assertNull(mirror.epoch())
            assertTrue(mirror.snapshot.value.deadLetters.isEmpty())
        }

    @Test
    fun `pending orders parents before children`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.record(message("m1", chatId = "c1", updatedAt = 3))
            mirror.record(chat("c1", updatedAt = 2))
            mirror.record(project("p1", updatedAt = 1))

            assertEquals(listOf("p1", "c1", "m1"), mirror.pending().map { it.id })
        }

    private fun title(
        mirror: SyncMirror,
        id: String,
    ) = mirror.snapshot.value.records
        .getValue(id)
        .change.fields
        ?.get("title")
        ?.jsonPrimitive
        ?.content

    private fun chat(
        id: String,
        title: String = "Chat",
        updatedAt: Long = 1,
        seq: Long? = null,
    ) = SyncChange(
        entity = SyncEntity.Chat,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = "mac",
        seq = seq,
        fields =
            buildJsonObject {
                put("project_id", null as String?)
                put("title", title)
                put("created_at", updatedAt)
            },
    )

    private fun message(
        id: String,
        chatId: String,
        updatedAt: Long,
    ) = SyncChange(
        entity = SyncEntity.Message,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = "phone",
        fields =
            buildJsonObject {
                put("chat_id", chatId)
                put("role", "user")
                put("content", "hi")
                put("created_at", updatedAt)
            },
    )

    private fun project(
        id: String,
        updatedAt: Long,
    ) = SyncChange(
        entity = SyncEntity.Project,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = "phone",
        fields = JsonObject(emptyMap()),
    )
}
