// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import com.doyledit.sotto.R

/**
 * Posts the completion notification when a model download finishes (issue #226). The
 * picker's ViewModel depends on this narrow port, not on the Android framework, so a test
 * injects a fake and asserts the notification fires once the pull completes (and never on a
 * failed pull).
 */
fun interface ModelDownloadNotifier {
    /**
     * Announce that [model] finished downloading.
     *
     * @param model the backend tag that was pulled.
     */
    fun downloadComplete(model: String)

    companion object {
        /** A notifier that does nothing, used before a Mac is paired and in tests by default. */
        val NONE: ModelDownloadNotifier = ModelDownloadNotifier { }
    }
}

/**
 * The production [ModelDownloadNotifier]: it posts an Android notification on a dedicated
 * "downloads" channel (`POST_NOTIFICATIONS` is already declared and requested at launch).
 * The channel is created idempotently on first use, matching [com.doyledit.sotto.ToolLoopService].
 *
 * @property context the application context used to reach the notification manager and strings.
 */
class AndroidModelDownloadNotifier(
    private val context: Context,
) : ModelDownloadNotifier {
    override fun downloadComplete(model: String) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                context.getString(R.string.model_download_channel_name),
                NotificationManager.IMPORTANCE_DEFAULT,
            ),
        )
        val notification: Notification =
            Notification.Builder(context, CHANNEL_ID)
                .setContentTitle(context.getString(R.string.model_download_complete_title))
                .setContentText(context.getString(R.string.model_download_complete_text, model))
                .setSmallIcon(R.mipmap.ic_launcher)
                .setAutoCancel(true)
                .build()
        manager.notify(NOTIFICATION_ID, notification)
    }

    private companion object {
        const val CHANNEL_ID = "sotto_model_downloads"
        const val NOTIFICATION_ID = 1002
    }
}
