// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [NotificationToolExecutor] (docs/specs/tools.md section 6, `read_notifications`).
 * They drive the executor against a fake [NotificationAccess] seam, covering the listener-not-
 * enabled `unavailable` path, the flattened active-notification read, and a read error.
 */
class NotificationToolExecutorTest {
    private class FakeAccess(
        private val enabled: Boolean,
        private val notifications: List<NotificationSummary> = emptyList(),
        private val throwOnActive: Exception? = null,
    ) : NotificationAccess {
        override fun isEnabled(): Boolean = enabled

        override fun active(): List<NotificationSummary> {
            throwOnActive?.let { throw it }
            return notifications
        }
    }

    @Test
    fun listenerNotEnabledIsUnavailable() =
        runBlocking {
            val outcome =
                NotificationToolExecutor(FakeAccess(enabled = false)).execute("read_notifications", buildJsonObject { })

            assertEquals("permission_missing", (outcome as ToolOutcome.Unavailable).code)
        }

    @Test
    fun activeNotificationsAreFlattened() =
        runBlocking {
            val access =
                FakeAccess(
                    enabled = true,
                    notifications =
                        listOf(
                            NotificationSummary("com.app.mail", "Inbox", "1 new message"),
                            NotificationSummary("com.app.chat", null, null),
                        ),
                )
            val outcome = NotificationToolExecutor(access).execute("read_notifications", buildJsonObject { })
            val output = (outcome as ToolOutcome.Ok).output.jsonObject

            assertEquals(2, (output["count"] as JsonPrimitive).intOrNull)
            val first = output["notifications"]!!.jsonArray[0].jsonObject
            assertEquals("com.app.mail", (first["app"] as JsonPrimitive).contentOrNull)
            assertEquals("Inbox", (first["title"] as JsonPrimitive).contentOrNull)
            val second = output["notifications"]!!.jsonArray[1].jsonObject
            assertTrue("absent title and text are omitted", !second.containsKey("title") && !second.containsKey("text"))
        }

    @Test
    fun readErrorMapsToFailed() =
        runBlocking {
            val access = FakeAccess(enabled = true, throwOnActive = IllegalStateException("disconnected"))
            val outcome = NotificationToolExecutor(access).execute("read_notifications", buildJsonObject { })

            assertEquals("notifications_failed", (outcome as ToolOutcome.Failed).code)
        }
}
