// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import com.doyledit.sotto.MainActivity
import com.doyledit.sotto.R

/**
 * The on-device [Notifier]: it renders a [SottoAlert] as a system notification (issue #301).
 *
 * The [AlertChannel]s are registered up front, so they appear in the app's notification
 * settings before the first alert is raised and the user can silence a category (say, errors)
 * without silencing a waiting confirmation. Channel importance is fixed by the platform
 * once created; the ids are stable so a user's later change to a channel is not reset by an
 * upgrade.
 *
 * Every alert is `VISIBILITY_PRIVATE` and carries a title-only public version, which is what the
 * lock screen shows for a user who has turned sensitive content off there. Note the platform
 * default is to show private notifications in full, so this is the redaction hook Android gives
 * an app, not a guarantee that a reply preview never reaches a locked screen; the guarantee lives
 * in the system setting, which is the user's to make.
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 */
class AndroidNotifier(context: Context) : Notifier {
    private val appContext = context.applicationContext
    private val manager = appContext.getSystemService(NotificationManager::class.java)

    init {
        // Remove the retired "Replies" channel (issue #388): a per-reply proactive notification
        // was pure noise and is gone, but a user who ran an earlier build still has the OS channel,
        // which would otherwise linger empty in the app's notification settings forever.
        manager.deleteNotificationChannel(RETIRED_PROACTIVE_CHANNEL_ID)
        AlertChannel.entries.forEach { channel ->
            manager.createNotificationChannel(
                NotificationChannel(channel.id, appContext.getString(channel.nameRes), channel.platformImportance())
                    .apply { description = appContext.getString(channel.descriptionRes) },
            )
        }
    }

    override fun post(alert: SottoAlert) {
        // Android 13+ drops a notification posted without POST_NOTIFICATIONS anyway; checking
        // first keeps the app from building one the user has said they do not want.
        if (!manager.areNotificationsEnabled()) return
        manager.notify(alert.slot.notificationId, build(alert))
    }

    override fun clear(slot: AlertSlot) {
        manager.cancel(slot.notificationId)
    }

    private fun build(alert: SottoAlert): Notification =
        Notification.Builder(appContext, alert.channel.id)
            .setContentTitle(alert.title)
            .setContentText(alert.body)
            .setStyle(Notification.BigTextStyle().bigText(alert.body))
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentIntent(openApp())
            .setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setPublicVersion(redacted(alert))
            .build()

    /** The lock-screen stand-in: what happened, with none of what was said. */
    private fun redacted(alert: SottoAlert): Notification =
        Notification.Builder(appContext, alert.channel.id)
            .setContentTitle(alert.title)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentIntent(openApp())
            .setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .build()

    private fun openApp(): PendingIntent =
        PendingIntent.getActivity(
            appContext,
            0,
            Intent(appContext, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
}

/** The id of the removed proactive-replies channel, deleted on upgrade so it stops lingering. */
private const val RETIRED_PROACTIVE_CHANNEL_ID = "sotto_proactive"

/** The channel's user-visible name in the system notification settings. */
private val AlertChannel.nameRes: Int
    get() =
        when (this) {
            AlertChannel.ACTIONS -> R.string.alert_channel_actions_name
            AlertChannel.ERRORS -> R.string.alert_channel_errors_name
        }

/** The one-line explanation shown under the channel's name. */
private val AlertChannel.descriptionRes: Int
    get() =
        when (this) {
            AlertChannel.ACTIONS -> R.string.alert_channel_actions_description
            AlertChannel.ERRORS -> R.string.alert_channel_errors_description
        }

/** Map the app's own importance onto the platform constant. */
private fun AlertChannel.platformImportance(): Int =
    when (importance) {
        AlertImportance.LOW -> NotificationManager.IMPORTANCE_LOW
        AlertImportance.DEFAULT -> NotificationManager.IMPORTANCE_DEFAULT
        AlertImportance.HIGH -> NotificationManager.IMPORTANCE_HIGH
    }
