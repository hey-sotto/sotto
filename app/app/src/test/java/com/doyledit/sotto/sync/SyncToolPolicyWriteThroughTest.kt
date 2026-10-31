// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.tools.ToolToggle
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A Tools-screen toggle becomes a replicated `tool_toggle` row rather than the interim
 * one-way PUT (docs/specs/sync.md section 7.4). `test:ci`: mirror only, no transport.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SyncToolPolicyWriteThroughTest {
    @Test
    fun `a toggle is recorded as a dirty tool_toggle change under its deterministic id`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val writeThrough = SyncToolPolicyWriteThrough(SyncOutbox(mirror))

            writeThrough.write(ToolToggle("send_sms", true, 1_719_500_000_000, "default"))

            val pending = mirror.pending().single()
            assertEquals("tool:global:send_sms", pending.id)
            assertEquals(SyncEntity.ToolToggle, pending.entity)
            assertEquals(1_719_500_000_000L, pending.updatedAt)
            assertEquals("send_sms", pending.fields?.get("tool_id")?.jsonPrimitive?.content)
            assertEquals("global", pending.fields?.get("scope")?.jsonPrimitive?.content)
            assertEquals(true, pending.fields?.get("enabled")?.jsonPrimitive?.booleanOrNull)
            assertEquals("default", pending.fields?.get("confirm")?.jsonPrimitive?.content)
        }

    @Test
    fun `writeThroughCarriesConfirm`() =
        runTest {
            val mirror = InMemorySyncMirror()

            SyncToolPolicyWriteThrough(SyncOutbox(mirror)).write(ToolToggle("place_call", true, 9L, "always"))

            val pending = mirror.pending().single()
            assertEquals("always", pending.fields?.get("confirm")?.jsonPrimitive?.content)
            assertEquals(9L, pending.updatedAt)
        }

    @Test
    fun `flipping the same toggle twice converges on one row`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val writeThrough = SyncToolPolicyWriteThrough(SyncOutbox(mirror))

            writeThrough.write(ToolToggle("send_sms", true, 1L, "default"))
            writeThrough.write(ToolToggle("send_sms", false, 2L, "default"))

            val pending = mirror.pending().single()
            assertEquals(2L, pending.updatedAt)
            assertEquals(false, pending.fields?.get("enabled")?.jsonPrimitive?.booleanOrNull)
        }

    @Test
    fun `the writer id known from a prior session is stamped at write time`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror) { "phone-endpoint" }

            SyncToolPolicyWriteThrough(outbox).write(ToolToggle("send_sms", true, 5L, "default"))

            assertEquals("phone-endpoint", mirror.pending().single().updatedBy)
        }

    @Test
    fun `an offline toggle waits dirty until a session drains, then is pushed`() =
        runTest {
            val mirror = InMemorySyncMirror()
            val outbox = SyncOutbox(mirror)
            SyncToolPolicyWriteThrough(outbox).write(ToolToggle("read_clipboard", true, 5L, "default"))
            val stream = FakeSyncStream()
            backgroundScope.launch {
                SyncSession(stream, mirror, outbox, pingIntervalMillis = FOREVER, now = { 1L }).run()
            }

            runCurrent()
            stream.reply(
                buildJsonObject {
                    put("type", "hello_ack")
                    put("epoch", "e1")
                    put("full_resync", false)
                    put("head", 0)
                },
            )
            runCurrent()

            assertTrue("nothing is pushed before the drain", stream.sentOfType("push").isEmpty())

            stream.reply(
                buildJsonObject {
                    put("type", "batch")
                    putJsonArray("changes") {}
                    put("next_cursor", 0)
                    put("has_more", false)
                },
            )
            runCurrent()

            val pushed = stream.onlySentOfType("push")["changes"]?.jsonArray?.single()?.jsonObject
            assertEquals("tool:global:read_clipboard", pushed?.get("id")?.jsonPrimitive?.content)
            assertEquals("phone-endpoint", pushed?.get("updated_by")?.jsonPrimitive?.content)
        }

    private companion object {
        /** A keepalive interval the test never advances to. */
        const val FOREVER = 1_000_000_000L
    }
}
