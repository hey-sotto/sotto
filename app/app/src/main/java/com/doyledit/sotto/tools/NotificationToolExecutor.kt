// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** One active notification, flattened for the model (docs/specs/tools.md section 6). */
data class NotificationSummary(
    val app: String,
    val title: String?,
    val text: String?,
)

/**
 * Exposes the phone's active notifications (docs/specs/tools.md section 6, `read_notifications`).
 * Notification access is a special access, not a runtime permission: the user grants the SOTTO
 * notification listener in system settings. The on-device implementation is backed by a
 * `NotificationListenerService`; unit tests supply a fake so the executor's gate and mapping run
 * without one.
 */
interface NotificationAccess {
    /** Whether the notification listener is currently enabled for this app. */
    fun isEnabled(): Boolean

    /** The active notifications right now. */
    fun active(): List<NotificationSummary>
}

/**
 * The on-device executor for `read_notifications` (docs/specs/tools.md section 6). It takes no
 * arguments. It reports [ToolOutcome.Unavailable] when the notification listener is not enabled
 * (so the model can tell the user to grant it), [ToolOutcome.Ok] with the flattened active
 * notifications, or [ToolOutcome.Failed] on a read error.
 *
 * `read_notifications` is medium-risk; the enablement gate here is defense in depth behind the
 * handler's capability gate.
 *
 * Arguments:
 *     notifications: The notification-access seam.
 */
class NotificationToolExecutor(private val notifications: NotificationAccess) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        if (!notifications.isEnabled()) return ToolOutcome.Unavailable("permission_missing")
        return runCatching {
            val active = notifications.active()
            ToolOutcome.Ok(
                buildJsonObject {
                    put("count", active.size)
                    put(
                        "notifications",
                        buildJsonArray {
                            active.forEach { summary ->
                                add(
                                    buildJsonObject {
                                        put("app", summary.app)
                                        summary.title?.let { put("title", it) }
                                        summary.text?.let { put("text", it) }
                                    },
                                )
                            }
                        },
                    )
                },
            )
        }.getOrElse { failure ->
            if (failure is CancellationException || failure !is Exception) throw failure
            ToolOutcome.Failed("notifications_failed", failure.message ?: "The notifications could not be read.")
        }
    }
}
