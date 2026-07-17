// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.app.Notification
import android.content.Context
import android.service.notification.NotificationListenerService
import androidx.core.app.NotificationManagerCompat

/**
 * The `NotificationListenerService` backing `read_notifications` (docs/specs/tools.md section 6).
 * Android binds one instance once the user enables the SOTTO listener in system settings; that
 * connected instance is the only handle to the live notification set, so it is held here for the
 * [NotificationAccess] seam to read. Audio and message content is never persisted: the read is a
 * live snapshot, matching the design's ephemeral posture.
 */
class SottoNotificationListenerService : NotificationListenerService() {
    // A bind or unbind IS the `notifications` grant moving, and these callbacks are the only place
    // the app learns of it: the user grants the listener over in system settings, so no result
    // ever reaches the Tools screen. Poking the loop is what re-reports the capability
    // (docs/specs/tools.md section 4.3, "whenever a grant changes"); without it an enabled
    // read_notifications would stay in the Mac's tier two for the life of the control stream.
    override fun onListenerConnected() {
        connected = this
        ToolLoop.getInstance(this).notifyCapabilitiesChanged()
    }

    override fun onListenerDisconnected() {
        if (connected === this) connected = null
        ToolLoop.getInstance(this).notifyCapabilitiesChanged()
    }

    companion object {
        @Volatile
        private var connected: SottoNotificationListenerService? = null

        /**
         * A [NotificationAccess] over this service and the system enablement flag. It reports
         * enabled only when the user has granted the listener and Android has bound it, and reads
         * the live active notifications from the connected instance.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun access(context: Context): NotificationAccess {
            val app = context.applicationContext
            return object : NotificationAccess {
                override fun isEnabled(): Boolean =
                    app.packageName in NotificationManagerCompat.getEnabledListenerPackages(app) &&
                        connected != null

                override fun active(): List<NotificationSummary> =
                    connected?.activeNotifications.orEmpty().map { posted ->
                        val extras = posted.notification.extras
                        NotificationSummary(
                            app = posted.packageName,
                            title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString(),
                            text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString(),
                        )
                    }
            }
        }
    }
}
