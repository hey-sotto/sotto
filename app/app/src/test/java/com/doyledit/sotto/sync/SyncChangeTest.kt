// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The change-record wire codec and the last-write-wins rule (docs/specs/sync.md sections
 * 3, 4 and 4.1). These are `test:ci` checks: pure JSON and comparison logic, no transport.
 */
class SyncChangeTest {
    @Test
    fun `an upsert renders every wire field and omits an absent seq`() {
        val change =
            SyncChange(
                entity = SyncEntity.Chat,
                id = "0190d3a0-1111-7000-8000-000000000001",
                op = SyncOp.Upsert,
                updatedAt = 1_719_500_009_000L,
                updatedBy = "phone",
                fields = buildJsonObject { put("title", "Quick question") },
            )

        val wire = change.toWire()

        assertEquals("chat", wire["entity"]?.jsonPrimitive?.content)
        assertEquals("upsert", wire["op"]?.jsonPrimitive?.content)
        assertEquals("1719500009000", wire["updated_at"]?.jsonPrimitive?.content)
        assertEquals("phone", wire["updated_by"]?.jsonPrimitive?.content)
        assertEquals("Quick question", wire["fields"]?.jsonObject?.get("title")?.jsonPrimitive?.content)
        assertNull(wire["seq"])
    }

    @Test
    fun `a delete carries no fields`() {
        val change =
            SyncChange(
                entity = SyncEntity.Project,
                id = "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f",
                op = SyncOp.Delete,
                updatedAt = 1L,
                updatedBy = "phone",
            )

        assertNull(change.toWire()["fields"])
        assertTrue(change.isDelete)
    }

    @Test
    fun `a Mac-emitted record round-trips through the codec`() {
        val wire =
            Json.parseToJsonElement(
                """
                {"entity":"message","id":"0190d3a0-2222-7000-8000-000000000002","op":"upsert",
                 "updated_at":1719500050000,"updated_by":"mac","seq":44120,
                 "fields":{"chat_id":"c1","role":"assistant","content":"Done.","created_at":1719500050000}}
                """.trimIndent(),
            ).jsonObject

        val change = SyncChange.fromWire(wire)

        assertEquals(SyncEntity.Message, change?.entity)
        assertEquals(44_120L, change?.seq)
        assertEquals("Done.", change?.fields?.get("content")?.jsonPrimitive?.content)
        assertEquals(wire, change?.toWire())
    }

    @Test
    fun `an unknown entity decodes to null rather than throwing`() {
        val wire =
            buildJsonObject {
                put("entity", "attachment")
                put("id", "x")
                put("op", "upsert")
                put("updated_at", 1)
                put("updated_by", "mac")
                put("fields", JsonObject(emptyMap()))
            }

        assertNull(SyncChange.fromWire(wire))
    }

    @Test
    fun `a record missing the LWW clock decodes to null`() {
        val wire =
            buildJsonObject {
                put("entity", "chat")
                put("id", "x")
                put("op", "upsert")
                put("updated_by", "mac")
            }

        assertNull(SyncChange.fromWire(wire))
    }

    @Test
    fun `a higher updated_at wins`() {
        val older = change(updatedAt = 10, updatedBy = "zzz")
        val newer = change(updatedAt = 11, updatedBy = "aaa")

        assertTrue(newer.wins(older))
        assertTrue(!older.wins(newer))
    }

    @Test
    fun `an equal clock is broken by the higher device id`() {
        val low = change(updatedAt = 10, updatedBy = "aaa")
        val high = change(updatedAt = 10, updatedBy = "zzz")

        assertTrue(high.wins(low))
        assertTrue(!low.wins(high))
        assertTrue(!low.wins(low))
    }

    @Test
    fun `anything wins against no stored record`() {
        assertTrue(change(updatedAt = 0, updatedBy = "").wins(null))
    }

    @Test
    fun `a tool toggle id is deterministic per scope and tool`() {
        assertEquals("tool:global:send_sms", toolToggleId(SyncScope.GLOBAL, "send_sms"))
        assertEquals("tool:p1:calendar_write", toolToggleId("p1", "calendar_write"))
    }

    private fun change(
        updatedAt: Long,
        updatedBy: String,
    ) = SyncChange(
        entity = SyncEntity.Chat,
        id = "c1",
        op = SyncOp.Upsert,
        updatedAt = updatedAt,
        updatedBy = updatedBy,
        fields = JsonObject(emptyMap()),
    )
}
